import Link from "next/link";
import { notFound } from "next/navigation";
import { ChevronRight, LockKeyhole } from "lucide-react";
import { viewer, configured, signIn } from "@/auth";
import { Fault } from "@/lib/policy";
import { getJob, jobs, usage, type Job } from "@/lib/store";
import { refresh } from "@/lib/objects";
import { Submit, Maintain, Resume } from "../forms";

const titles: Record<string, string> = {
  submit: "提交模组",
  dashboard: "我的投稿",
  submissions: "任务详情",
  "admin/reviews": "投稿审核",
  "admin/storage": "存储用量",
  "admin/sync": "同步与撤销",
};
const kinds: Record<string, string> = {
  upload: "ZIP 上传",
  github: "仓库发现",
  nexus: "Nexus 来源",
  submission: "模组投稿",
  sync: "同步检查",
  revoke: "撤销申请",
};
const states: Record<string, string> = {
  creating: "正在创建",
  proposing: "等待确认 PR",
  merged: "已合并",
  queued: "等待扫描资源",
  pending: "已排队",
  uploading: "等待上传",
  metadata: "来源已登记",
  expired: "已过期",
  failed: "处理失败",
  review: "待审核",
  reviewing: "审核中",
  approved: "初审通过",
  rejected: "已退回",
  scanning: "扫描中",
  ready: "扫描通过",
  requested: "已申请",
};
const fields: Record<string, string> = {
  name: "名称",
  modId: "注册 ID",
  author: "作者",
  loader: "加载器",
  pluginId: "插件 ID",
  version: "版本",
  filename: "附件",
  repo: "仓库",
  sourceUrl: "Nexus 来源",
  fileId: "Nexus 文件 ID",
  sha256: "SHA256",
  warnings: "需人工检查",
  reportHash: "报告摘要",
  description: "简介",
  reason: "审核理由",
  reviewer: "初审人",
};
function List({ rows }: { rows: Job[] }) {
  return (
    <div className="panel">
      {rows.length ? (
        rows.map((j) => (
          <Link className="entry" key={j.id} href={"/submissions/" + j.id}>
            <div>
              <b>
                {String(
                  j.data.name ||
                    j.data.filename ||
                    j.data.modId ||
                    kinds[j.kind],
                )}
              </b>
              <small>
                {kinds[j.kind]} ·{" "}
                {new Date(j.created)
                  .toISOString()
                  .slice(0, 16)
                  .replace("T", " ")}{" "}
                UTC
              </small>
            </div>
            <span className="pill">{states[j.status]}</span>
            <ChevronRight size={16} />
          </Link>
        ))
      ) : (
        <div className="center">
          <p>暂无记录</p>
          <Link className="button" href="/submit">
            提交模组
          </Link>
        </div>
      )}
    </div>
  );
}
export default async function Panel({
  params,
  searchParams,
}: {
  params: Promise<{ panel: string[] }>;
  searchParams: Promise<{ job?: string }>;
}) {
  const { panel } = await params,
    detail = panel[0] === "submissions" && panel.length === 2,
    route = detail ? "submissions" : panel.join("/");
  if (!Object.hasOwn(titles, route) || (!detail && route === "submissions"))
    notFound();
  const admin = route.startsWith("admin/"),
    user = await viewer();
  if (admin && user && !user.admin) notFound();
  let content: React.ReactNode;
  if (!user || (admin && Date.now() - user.issued > 900000)) {
    content = (
      <div className="panel center">
        <LockKeyhole size={30} />
        <h2>{configured ? "需要 GitHub 身份验证" : "投稿服务尚未开放"}</h2>
        <p>
          {configured
            ? "登录后即可继续。敏感操作需要最近 15 分钟内的登录。"
            : "目前可浏览模组目录及打包规范。"}
        </p>
        {configured ? (
          <form
            action={async () => {
              "use server";
              await signIn("github", { redirectTo: "/" + route });
            }}
          >
            <button>使用 GitHub 登录</button>
          </form>
        ) : (
          <Link className="button" href="/mods">
            浏览模组
          </Link>
        )}
      </div>
    );
  } else {
    try {
      if (detail) {
        const j = await refresh(await getJob(panel[1], user)),
          data = j.data;
        content = (
          <section className="panel stack">
            <div className="row">
              <h2>{kinds[j.kind]}</h2>
              <span className="pill">{states[j.status]}</span>
            </div>
            <dl>
              {Object.entries(fields).map(([k, v]) =>
                data[k] && String(data[k]) ? (
                  <div key={k}>
                    <dt>{v}</dt>
                    <dd>{String(data[k])}</dd>
                  </div>
                ) : null,
              )}
            </dl>
            {j.status === "proposing" && j.owner === user.id && (
              <Resume id={j.id} />
            )}
            {["queued", "scanning"].includes(j.status) && (
              <Link href={"/submissions/" + j.id}>刷新任务状态</Link>
            )}
            {["failed", "expired"].includes(j.status) && (
              <Link href={j.kind === "sync" ? "/admin/sync" : "/submit"}>
                检查输入后重新提交
              </Link>
            )}
            {j.status === "ready" &&
              j.owner === user.id &&
              ["github", "upload"].includes(j.kind) && (
                <Link className="button" href={"/submit?job=" + j.id}>
                  继续投稿
                </Link>
              )}
            {typeof data.url === "string" && (
              <a href={data.url}>查看 GitHub PR</a>
            )}
            {user.admin && j.owner !== user.id && j.status === "review" && (
              <Maintain mode="review" job={j} />
            )}
          </section>
        );
      } else if (route === "submit") {
        const id = (await searchParams).job;
        const job = id
          ? await refresh(await getJob(id, user, false))
          : undefined;
        if (
          job &&
          (!["github", "upload"].includes(job.kind) ||
            !["ready", "queued", "scanning"].includes(job.status))
        )
          notFound();
        content = <Submit initial={job} />;
      } else if (route === "admin/storage") {
        const rows = await usage();
        content = (
          <div className="panel">
            <h2>门户上传记录</h2>
            <p>按状态汇总申报大小，非 R2 实际账单。</p>
            {rows.length
              ? rows.map((row) => (
                  <div key={String(row.status)} className="entry">
                    <b>{states[String(row.status)]}</b>
                    <span>{String(row.count)} 个文件</span>
                    <span>{(Number(row.bytes) / 1048576).toFixed(2)} MiB</span>
                  </div>
                ))
              : "暂无上传"}
          </div>
        );
      } else if (route === "admin/sync")
        content = (
          <div className="stack">
            <section className="panel">
              <h2>手动检查发布附件</h2>
              <Maintain mode="sync" />
            </section>
            <section className="panel">
              <h2>发起撤销 PR</h2>
              <Maintain mode="revoke" />
            </section>
          </div>
        );
      else content = <List rows={await jobs(user, admin)} />;
    } catch (e) {
      if (e instanceof Fault && [403, 404].includes(e.status)) notFound();
      throw e;
    }
  }
  return (
    <section className="workspace">
      <div className="eyebrow">DEFILADE / {admin ? "ADMIN" : "WORKSPACE"}</div>
      <h1>{titles[route]}</h1>
      {user?.admin && (
        <nav className="admin">
          <Link href="/admin/reviews">投稿审核</Link>
          <Link href="/admin/sync">同步与撤销</Link>
          <Link href="/admin/storage">存储用量</Link>
        </nav>
      )}
      {content}
    </section>
  );
}
