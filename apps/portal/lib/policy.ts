import { z } from "zod";

export class Fault extends Error {
  constructor(
    public status: number,
    public code: string,
    message: string,
  ) {
    super(message);
  }
}
export function insist(
  ok: unknown,
  status: number,
  code: string,
  message: string,
): asserts ok {
  if (!ok) throw new Fault(status, code, message);
}
export function env(key: string) {
  const value = process.env[key]?.trim();
  insist(value, 503, "configuration", "服务尚未配置完成");
  return value;
}
export type Actor = { id: string; admin: boolean; issued: number };
export function actor(id: string, issued: number): Actor {
  insist(/^[1-9]\d{0,14}$/.test(id), 401, "login", "请先使用 GitHub 登录");
  return {
    id,
    issued,
    admin: (process.env.PORTAL_ADMIN_IDS || "")
      .split(",")
      .map((s) => s.trim())
      .includes(id),
  };
}
export function own(user: Actor, owner: string, readOnly = false) {
  insist(
    owner === user.id || (readOnly && user.admin),
    403,
    "ownership",
    "无权访问此记录",
  );
}
export function admin(user: Actor, owner?: string) {
  insist(
    user.admin && user.id !== owner,
    403,
    "reviewer",
    "需要独立维护者权限",
  );
  insist(
    Date.now() - user.issued < 900_000,
    401,
    "reauth",
    "请重新登录后执行敏感操作",
  );
}
export function checkWrite(request: Request, origin: string) {
  insist(
    request.headers.get("origin") === new URL(origin).origin &&
      request.headers.get("content-type")?.split(";")[0] === "application/json",
    403,
    "origin",
    "请求来源或格式不符",
  );
  return z.string().uuid().parse(request.headers.get("Idempotency-Key"));
}
export const MAX = 64 * 1024 * 1024;
export const hash = z.string().regex(/^[0-9a-f]{64}$/);
export const modId = z.string().regex(/^[a-z0-9][a-z0-9.-]{1,126}[a-z0-9]$/);
export const upload = z
  .object({
    filename: z.string().regex(/^[^\\/\x00-\x1f]{1,180}\.zip$/i),
    size: z.number().int().positive().max(MAX),
    sha256: hash,
    nexusJobId: z.uuid().optional(),
  })
  .strict();
export const metadata = z
  .object({
    modId,
    name: z.string().trim().min(1).max(100),
    description: z.string().trim().max(2000),
    author: z.string().trim().min(1).max(100),
  })
  .strict();
export const submission = z
  .object({
    metadata,
    jobId: z.string().uuid(),
    permissionClaim: z.literal(true),
  })
  .strict();
export const review = z
  .object({
    decision: z.enum(["approve", "reject"]),
    reportHash: hash,
    reason: z.string().trim().min(2).max(500),
  })
  .strict();
export const revocation = z.discriminatedUnion("scope", [
  z
    .object({
      scope: z.literal("hash"),
      sha256: hash,
      reason: z.string().trim().min(2).max(500),
    })
    .strict(),
  z
    .object({
      scope: z.literal("release"),
      modId,
      releaseId: z.string().regex(/^[\w-]{1,80}$/),
      reason: z.string().trim().min(2).max(500),
    })
    .strict(),
]);
export function githubRepo(value: string) {
  const match =
    /^(?:https:\/\/github\.com\/)?([\w-]{1,39})\/([\w-][\w.-]{0,99})\/?$/.exec(
      value.trim(),
    );
  insist(match, 400, "repository", "请输入 GitHub 用户/仓库或仓库首页地址");
  return { owner: match[1], repo: match[2] };
}
