import { randomUUID } from "node:crypto";
import { z } from "zod";
import { requireUser } from "@/auth";
import {
  admin,
  checkWrite,
  env,
  Fault,
  insist,
  modId,
  review,
  revocation,
  submission,
  upload,
  MAX,
  type Actor,
} from "@/lib/policy";
import { getJob, once, start, transition } from "@/lib/store";
import { discover, reviewPR, revokePR, submitPR, syncRepo } from "@/lib/github";
import { enqueue, refresh, signUpload } from "@/lib/objects";
import { discoverNexus } from "@/lib/nexus";

async function action(path: string, user: Actor, raw: unknown) {
  if (path === "discover") {
    const url = z.string().max(240);
    const input = z
      .discriminatedUnion("type", [
        z.strictObject({ type: z.literal("github"), url }),
        z.strictObject({
          type: z.literal("nexus"),
          url,
          fileId: z.number().int().positive().optional(),
        }),
      ])
      .parse(raw);
    if (input.type === "nexus") {
      const { nexus, ...metadata } = await discoverNexus(
        input.url,
        input.fileId,
      );
      const { modId: nexusModId, url: sourceUrl, ...origin } = nexus;
      const job = await start(user, "nexus", "metadata", {
        ...origin,
        nexusModId,
        sourceUrl,
        ...metadata,
      });
      return { jobId: job.id };
    }
    return enqueue(
      await start(user, "github", "pending", await discover(input.url)),
    );
  }
  if (path === "uploads") {
    if (
      raw &&
      typeof raw === "object" &&
      "size" in raw &&
      typeof raw.size === "number"
    )
      insist(raw.size <= MAX, 413, "size", "压缩包不能超过 64 MiB");
    const file = upload.parse(raw);
    let source: Record<string, unknown> = { type: "local" };
    if (file.nexusJobId) {
      const job = await getJob(file.nexusJobId, user, false);
      insist(
        job.kind === "nexus" &&
          job.status === "metadata" &&
          Date.now() - job.created < 600000,
        409,
        "nexus",
        "请重新确认 Nexus 来源",
      );
      source = job.data;
    }
    return signUpload(
      await start(
        user,
        "upload",
        "uploading",
        { ...file, ...source },
        file.size,
      ),
    );
  }
  const complete = path.match(/^uploads\/([^/]+)\/complete$/);
  if (complete) {
    const j = await getJob(z.uuid().parse(complete[1]), user, false);
    insist(j.kind === "upload", 409, "upload", "不是上传任务");
    return enqueue(j);
  }
  if (path === "submissions") {
    const data = submission.parse(raw),
      j = await refresh(await getJob(data.jobId, user, false));
    insist(
      ["github", "upload"].includes(j.kind) && j.status === "ready",
      409,
      "scan",
      "请等待扫描完成",
    );
    const draft = await start(
      user,
      "submission",
      "creating",
      { ...j.data, ...data.metadata, permissionClaim: true },
      0,
      j.id,
    );
    try {
      const pr = await submitPR(user, draft.id, data.metadata, j);
      await transition(draft, "review", { ...draft.data, ...pr });
      return { submissionId: draft.id, ...pr };
    } catch (e) {
      await transition(draft, "failed");
      throw e;
    }
  }
  admin(user);
  const decision = path.match(/^admin\/reviews\/([^/]+)$/);
  if (decision) {
    const j = await getJob(z.uuid().parse(decision[1]), user),
      input = review.parse(raw);
    admin(user, j.owner);
    insist(
      j.kind === "submission" &&
        j.status === "review" &&
        input.reportHash === j.data.reportHash,
      409,
      "review",
      "候选或报告已更改",
    );
    const pending = await transition(j, "reviewing");
    try {
      await reviewPR(j, input.decision === "approve", user.id);
    } catch (e) {
      await transition(pending, "review");
      throw e;
    }
    return transition(
      pending,
      input.decision === "approve" ? "approved" : "rejected",
      { ...j.data, ...input, reviewer: user.id, reviewedAt: Date.now() },
    );
  }
  if (path === "admin/sync") {
    const input = z.object({ modId }).strict().parse(raw);
    return enqueue(
      await start(user, "sync", "pending", {
        ...(await syncRepo(input.modId)),
        ...input,
      }),
    );
  }
  if (path === "admin/revoke") {
    const input = revocation.parse(raw),
      j = await start(user, "revoke", "creating", input);
    try {
      const pr = await revokePR(j.id, input);
      await transition(j, "requested", { ...input, ...pr });
      return { jobId: j.id, ...pr };
    } catch (e) {
      await transition(j, "failed");
      throw e;
    }
  }
  throw new Fault(404, "missing", "接口不存在");
}

async function handle(
  req: Request,
  ctx: { params: Promise<{ path: string[] }> },
) {
  const requestId = randomUUID();
  try {
    const user = await requireUser(),
      path = (await ctx.params).path.join("/");
    if (req.method === "GET") {
      const match = path.match(/^(jobs|submissions)\/([^/]+)$/);
      insist(match, 404, "missing", "接口不存在");
      const job = await getJob(z.uuid().parse(match[2]), user);
      insist(
        match[1] === "jobs" || job.kind === "submission",
        404,
        "missing",
        "投稿不存在",
      );
      return Response.json(await refresh(job), {
        headers: { "Cache-Control": "private, no-store" },
      });
    }
    const key = checkWrite(req, env("AUTH_URL"));
    insist(
      Number(req.headers.get("content-length") || 0) <= 16384,
      413,
      "size",
      "表单过大",
    );
    const body = await req.text();
    insist(Buffer.byteLength(body) <= 16384, 413, "size", "表单过大");
    const result = await once(user, path, key, body, () =>
      action(path, user, JSON.parse(body)),
    );
    return Response.json(result, {
      status: path === "uploads" ? 201 : 202,
      headers: { "Cache-Control": "private, no-store" },
    });
  } catch (e) {
    const error =
      e instanceof Fault
        ? e
        : e instanceof z.ZodError || e instanceof SyntaxError
          ? new Fault(400, "input", "请检查输入格式")
          : new Fault(503, "service", "上游服务暂时不可用，请稍后重试");
    if (error.status === 503)
      console.error(
        requestId,
        error.code,
        e instanceof Error ? e.name : "unknown",
      );
    return Response.json(
      { code: error.code, message: error.message, requestId },
      { status: error.status },
    );
  }
}
export { handle as GET, handle as POST };
