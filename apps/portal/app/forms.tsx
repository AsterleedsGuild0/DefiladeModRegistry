"use client";
import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { Upload, GitBranch, LoaderCircle } from "lucide-react";
import type { Job } from "@/lib/store";
import { MAX } from "@/lib/policy";

async function request(path: string, body?: unknown) {
  const payload = body ? JSON.stringify(body) : undefined;
  const retryKey = "portal:retry:" + path;
  const saved = payload && sessionStorage.getItem(retryKey);
  const previous = saved ? JSON.parse(saved) : null;
  const nonce =
    previous?.payload === payload ? previous?.nonce : crypto.randomUUID();
  if (payload)
    sessionStorage.setItem(retryKey, JSON.stringify({ payload, nonce }));
  const response = await fetch(
    "/api/" + path,
    body
      ? {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "Idempotency-Key": nonce,
          },
          body: payload,
        }
      : { cache: "no-store" },
  );
  const result = await response.json();
  if (
    payload &&
    (response.ok || response.status < 500) &&
    sessionStorage.getItem(retryKey) === JSON.stringify({ payload, nonce })
  )
    sessionStorage.removeItem(retryKey);
  if (!response.ok) throw Error(result.message || "请求失败");
  return result;
}
const reason = (e: unknown) =>
  e instanceof Error ? e.message : "请求失败，请稍后重试";
function Pending({ message }: { message: string }) {
  return (
    <p role="status" className="row">
      <LoaderCircle className="spin" size={18} />
      {message}
    </p>
  );
}
function ErrorNote({ message }: { message: string }) {
  return message ? <p role="alert">{message}</p> : null;
}
export function Resume({ id }: { id: string }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const router = useRouter();
  async function resume() {
    setBusy(true);
    try {
      await request(`proposals/${id}/resume`, {});
      router.refresh();
    } catch (e) {
      setError(reason(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <>
      <button disabled={busy} onClick={resume}>
        核对并继续创建 PR
      </button>
      <ErrorNote message={error} />
    </>
  );
}
export function Submit({ initial }: { initial?: Job }) {
  const [source, setSource] = useState("github"),
    [id, setId] = useState(initial?.id || ""),
    [job, setJob] = useState(initial),
    [busy, setBusy] = useState(""),
    [error, setError] = useState("");
  const router = useRouter();
  useEffect(() => {
    if (!id || job?.status === "ready") return;
    let stop = false,
      timer = 0,
      delay = 2000;
    async function poll() {
      try {
        const result: Job = await request("jobs/" + id);
        if (stop) return;
        if (result.status === "ready") {
          setJob(result);
          setBusy("");
          return;
        }
        if (!["queued", "scanning"].includes(result.status))
          throw Error("任务未通过检查。请核对安装包结构或联系维护者。");
        setBusy(
          result.status === "queued"
            ? "等待扫描资源，可从「我的投稿」查看进度。"
            : "正在隔离扫描，离开页面后可从「我的投稿」继续。",
        );
        delay = Math.min(delay * 1.6, 30000);
        timer = window.setTimeout(poll, delay);
      } catch (e) {
        if (!stop) {
          setBusy("");
          setId("");
          setError(reason(e));
        }
      }
    }
    setBusy("正在隔离扫描，离开页面后可从「我的投稿」继续。");
    void poll();
    return () => {
      stop = true;
      clearTimeout(timer);
    };
  }, [id, job]);
  async function select(form: FormData) {
    setError("");
    setBusy("正在检查来源…");
    try {
      if (source !== "github") {
        const file = form.get("file");
        if (
          !(file instanceof File) ||
          !file.size ||
          file.size > MAX ||
          !file.name.toLowerCase().endsWith(".zip")
        )
          throw Error("请选择不超过 64 MiB 的 ZIP");
        const bytes = await crypto.subtle.digest(
          "SHA-256",
          await file.arrayBuffer(),
        );
        const sha256 = Array.from(new Uint8Array(bytes), (b) =>
          b.toString(16).padStart(2, "0"),
        ).join("");
        const nexusJobId =
          source === "nexus"
            ? (
                await request("discover", {
                  type: "nexus",
                  url: form.get("nexusUrl"),
                  fileId: Number(form.get("fileId")) || undefined,
                })
              ).jobId
            : undefined;
        const { uploadId, putUrl } = await request("uploads", {
          filename: file.name,
          size: file.size,
          sha256,
          nexusJobId,
        });
        setBusy("正在上传至私有暂存桶…");
        const response = await fetch(putUrl, {
          method: "PUT",
          body: file,
          headers: { "Content-Type": "application/zip" },
          credentials: "omit",
          redirect: "error",
        });
        if (!response.ok) throw Error("上传失败，请确认文件和上传时限");
        setId((await request("uploads/" + uploadId + "/complete", {})).jobId);
      } else {
        setId(
          (
            await request("discover", {
              type: "github",
              url: form.get("url"),
              modId: form.get("registeredId") || undefined,
            })
          ).jobId,
        );
      }
    } catch (e) {
      setBusy("");
      setError(reason(e));
    }
  }
  async function submit(form: FormData) {
    setError("");
    setBusy("正在创建投稿 PR…");
    try {
      const { modId, name, author, description } = Object.fromEntries(form);
      const result = await request("submissions", {
        jobId: id,
        metadata: { modId, name, author, description },
        permissionClaim: form.has("claim"),
      });
      router.push("/submissions/" + result.submissionId);
    } catch (e) {
      setBusy("");
      setError(reason(e));
    }
  }
  const d = job?.status === "ready" ? job.data : null;
  return (
    <section className="panel">
      <div className="steps">
        {["选择来源", "自动扫描", "确认投稿"].map((s, i) => (
          <b
            key={s}
            aria-current={i === (d ? 2 : id ? 1 : 0) ? "step" : undefined}
          >
            0{i + 1}　{s}
          </b>
        ))}
      </div>
      {!id && !d && (
        <>
          <div className="tabs">
            <button
              disabled={!!busy}
              aria-pressed={source === "github"}
              onClick={() => setSource("github")}
            >
              <GitBranch size={17} />
              GitHub
            </button>
            <button
              disabled={!!busy}
              aria-pressed={source === "nexus"}
              onClick={() => setSource("nexus")}
            >
              Nexus
            </button>
            <button
              disabled={!!busy}
              aria-pressed={source === "local"}
              onClick={() => setSource("local")}
            >
              <Upload size={17} />
              本地 ZIP
            </button>
          </div>
          <form
            className="stack"
            onSubmit={(e) => {
              e.preventDefault();
              void select(new FormData(e.currentTarget));
            }}
          >
            {source === "nexus" && (
              <>
                <label>
                  Nexus 模组主页
                  <input
                    name="nexusUrl"
                    type="url"
                    required
                    placeholder="https://www.nexusmods.com/game/mods/123"
                  />
                </label>
                <label>
                  Nexus 文件 ID
                  <input
                    name="fileId"
                    type="number"
                    min="1"
                    max="9007199254740991"
                  />
                  <small>
                    已授权查询且有唯一首选主文件时可留空。请上传有权分发的原始
                    ZIP，平台不会代为下载。
                  </small>
                </label>
              </>
            )}
            {source !== "github" ? (
              <label>
                原始安装包（最大 64 MiB）
                <input name="file" type="file" required accept=".zip" />
              </label>
            ) : (
              <>
                <label>
                  GitHub 公开仓库
                  <input name="url" placeholder="owner/repository" required />
                </label>
                <label>
                  已登记的模组 ID（选填）
                  <input name="registeredId" placeholder="community.example" />
                  <small>
                    更新已有模组时可按登记规则筛选附件。新模组需要唯一的稳定版
                    ZIP。
                  </small>
                </label>
              </>
            )}
            <button disabled={!!busy}>检查并扫描</button>
          </form>
        </>
      )}
      {d && (
        <form
          className="stack"
          onSubmit={(e) => {
            e.preventDefault();
            void submit(new FormData(e.currentTarget));
          }}
        >
          <p>
            {String(d.loader).toUpperCase()} · {String(d.pluginId)} ·{" "}
            {String(d.version)} · {String(d.filename)}
          </p>
          {d.type === "nexus" && (
            <p>
              {String(d.sourceUrl)} · 文件 ID {String(d.fileId)} ·{" "}
              {d.verifiedMetadata ? "已查询元数据" : "作者填写，待核验"}
            </p>
          )}
          <label>
            注册 ID
            <input
              name="modId"
              required
              pattern="[a-z0-9][a-z0-9.\-]{1,126}[a-z0-9]"
              defaultValue={String(d.modId || "")}
              placeholder="community.example"
            />
            <small>更新已有模组时填原注册 ID，不是游戏插件 ID。</small>
          </label>
          <label>
            模组名称
            <input
              required
              name="name"
              maxLength={100}
              defaultValue={String(d.name || d.pluginId)}
            />
          </label>
          <label>
            作者
            <input
              name="author"
              required
              maxLength={100}
              defaultValue={String(d.author || "")}
            />
          </label>
          <label>
            简介
            <textarea
              name="description"
              maxLength={2000}
              defaultValue={String(d.description || "")}
            />
          </label>
          <label className="check">
            <input type="checkbox" name="claim" required />
            我拥有该模组的再分发权，允许平台审核、镜像并公开分发此版本。
          </label>
          <button disabled={!!busy}>确认并创建投稿 PR</button>
        </form>
      )}
      {busy && <Pending message={busy} />}
      <ErrorNote message={error} />
    </section>
  );
}
export function Maintain({
  mode,
  job,
}: {
  mode: "sync" | "revoke" | "review";
  job?: Job;
}) {
  const [busy, setBusy] = useState(false),
    [error, setError] = useState(""),
    [done, setDone] = useState(""),
    [scope, setScope] = useState("release");
  const router = useRouter();
  async function send(form: FormData) {
    setBusy(true);
    setError("");
    setDone("");
    try {
      const data = Object.fromEntries(form);
      const path = mode === "review" ? "reviews/" + job?.id : mode;
      const result = await request(
        "admin/" + path,
        mode === "review"
          ? { ...data, reportHash: job?.data.reportHash }
          : data,
      );
      setDone(
        mode === "review"
          ? "已记录初审结论"
          : mode === "sync"
            ? "已提交扫描任务"
            : "已创建撤销 PR，待维护者合并并发布",
      );
      if (result.jobId) router.push("/submissions/" + result.jobId);
      else router.refresh();
    } catch (e) {
      setError(reason(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <form
      className="stack"
      onSubmit={(e) => {
        e.preventDefault();
        void send(new FormData(e.currentTarget));
      }}
    >
      {mode === "review" && (
        <label>
          初审结论
          <select name="decision">
            <option value="reject">退回</option>
            <option value="approve">通过初审，不直接发布</option>
          </select>
        </label>
      )}
      {mode === "revoke" && (
        <label>
          撤销范围
          <select
            name="scope"
            value={scope}
            onChange={(e) => setScope(e.target.value)}
          >
            <option value="release">单次发布</option>
            <option value="hash">全局恶意文件</option>
          </select>
        </label>
      )}
      {mode !== "review" &&
        (scope === "hash" ? (
          <label>
            文件 SHA256
            <input name="sha256" pattern="[a-f0-9]{64}" required />
          </label>
        ) : (
          <label>
            注册 ID
            <input name="modId" required />
          </label>
        ))}
      {mode === "revoke" && scope === "release" && (
        <label>
          发布 ID
          <input name="releaseId" required />
        </label>
      )}
      {mode !== "sync" && (
        <label>
          理由
          <textarea name="reason" minLength={2} maxLength={500} required />
        </label>
      )}
      <button disabled={busy}>
        {mode === "sync"
          ? "同步 GitHub 最新版"
          : mode === "review"
            ? "提交审核结论"
            : "申请撤销"}
      </button>
      <ErrorNote message={error} />
      {done && <p role="status">{done}</p>}
    </form>
  );
}
