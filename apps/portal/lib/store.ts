import { getCloudflareContext } from "@opennextjs/cloudflare";
import { createHash, randomUUID } from "node:crypto";
import { insist, own, type Actor, MAX } from "./policy";

export function db() {
  return getCloudflareContext().env.DB;
}
export function digest(value: string | Buffer) {
  return createHash("sha256").update(value).digest("hex");
}
export type Job = {
  id: string;
  owner: string;
  kind: string;
  status: string;
  bytes: number;
  created: number;
  data: Record<string, unknown>;
};
function job(row: Record<string, unknown>): Job {
  return {
    id: String(row.id),
    owner: String(row.owner),
    kind: String(row.kind),
    status: String(row.status),
    bytes: Number(row.bytes),
    created: Number(row.created),
    data: JSON.parse(String(row.data)),
  };
}
export async function getJob(id: string, user: Actor, readOnly = true) {
  const row = await db()
    .prepare("SELECT * FROM jobs WHERE id=?")
    .bind(id)
    .first();
  insist(row, 404, "missing", "找不到该记录");
  own(user, String(row.owner), readOnly);
  return job(row);
}
export async function jobs(user: Actor, all = false) {
  insist(!all || user.admin, 403, "forbidden", "需要维护者权限");
  const query = db().prepare(
    `SELECT * FROM jobs ${all ? "" : "WHERE owner=?"} ORDER BY created DESC LIMIT 100`,
  );
  return (await (all ? query : query.bind(user.id)).all()).results.map(job);
}
export async function usage() {
  return (
    await db()
      .prepare(
        "SELECT status,count(*) AS count,sum(bytes) AS bytes FROM jobs WHERE kind='upload' GROUP BY status",
      )
      .all()
  ).results;
}
export async function start(
  user: Actor,
  kind: string,
  status: string,
  data: Job["data"],
  bytes = 0,
  parent: string | null = null,
  id: string = randomUUID(),
) {
  const now = Date.now();
  const database = db();
  const prior = await database
    .prepare(
      "SELECT * FROM jobs WHERE id=? OR parent=? ORDER BY id=? DESC LIMIT 1",
    )
    .bind(id, parent, id)
    .first();
  if (prior) {
    const existing = job(prior);
    own(user, existing.owner, false);
    insist(existing.kind === kind, 409, "duplicate", "请求关联的任务不匹配");
    if (existing.status !== "failed") {
      if (parent) {
        insist(
          ["modId", "name", "description", "author", "sha256"].every(
            (k) => existing.data[k] === data[k],
          ),
          409,
          "duplicate",
          "该候选已关联其他投稿内容",
        );
      }
      return existing;
    }
    if (existing.id === id) {
      if (parent || kind === "revoke")
        return transition(existing, "creating", data);
      if (kind === "github" || kind === "sync")
        return transition(existing, "pending", data);
      insist(false, 409, "failed", "原任务已失败，请新建上传");
    }
  }
  const values = [
    id,
    user.id,
    kind,
    status,
    bytes,
    now,
    JSON.stringify(data),
    parent,
  ];
  const insert = "INSERT INTO jobs SELECT ?,?,?,?,?,?,?,?";
  if (kind === "upload") {
    insist(bytes <= MAX && bytes > 0, 413, "size", "压缩包不能超过 64 MiB");
    const [, reservation] = await database.batch([
      database
        .prepare(
          "UPDATE jobs SET status='expired' WHERE owner=? AND status='uploading' AND created<=?",
        )
        .bind(user.id, now - 600000),
      database
        .prepare(
          `${insert} WHERE (
        SELECT count(*) FILTER (WHERE status='uploading') < 2 AND coalesce(sum(bytes),0) + ? <= ?
        FROM jobs WHERE owner=? AND created>? AND kind='upload' AND status NOT IN ('expired','failed')
      )`,
        )
        .bind(...values, bytes, 4 * MAX, user.id, now - 86400000),
    ]);
    insist(
      reservation.meta.changes,
      429,
      "quota",
      "同时最多上传 2 个包，24 小时内限 256 MiB",
    );
  } else if (parent) {
    const [, submission] = await database.batch([
      database
        .prepare(
          "UPDATE jobs SET parent=NULL WHERE parent=? AND status='failed'",
        )
        .bind(parent),
      database.prepare(`${insert} ON CONFLICT DO NOTHING`).bind(...values),
    ]);
    insist(
      submission.meta.changes,
      409,
      "duplicate",
      "该候选或模组已有待处理投稿",
    );
  } else {
    await database
      .prepare(insert)
      .bind(...values)
      .run();
  }
  return { id, owner: user.id, kind, status, bytes, created: now, data };
}
export async function transition(
  j: Job,
  status: string,
  data: Job["data"] = j.data,
) {
  const res = await db()
    .prepare(
      "UPDATE jobs SET status=?,data=? WHERE id=? AND owner=? AND status=?",
    )
    .bind(status, JSON.stringify(data), j.id, j.owner, j.status)
    .run();
  insist(res.meta.changes === 1, 409, "transition", "记录状态已改变，请刷新");
  return { ...j, status, data };
}
export async function once(
  user: Actor,
  operation: string,
  nonce: string,
  body: string,
  run: (jobId: string) => Promise<unknown>,
) {
  const now = Date.now(),
    key = [user.id, operation, nonce];
  const database = db(),
    hash = digest(body);
  const claim = randomUUID();
  const [, , existing] = await database.batch<{
    digest: string;
    result: string | null;
    claim: string;
    jobId: string;
  }>([
    database
      .prepare("DELETE FROM requests WHERE created<? AND deadline<=?")
      .bind(now - 86400000, now),
    database
      .prepare(
        `INSERT INTO requests(owner,operation,nonce,digest,created,claim,deadline,jobId)
      SELECT ?,?,?,?,?,?,?,? WHERE (
        SELECT count(*) FROM requests WHERE owner=? AND created>? AND NOT(operation=? AND nonce=?)
      ) < 20 ON CONFLICT(owner,operation,nonce) DO UPDATE SET
        claim=excluded.claim, deadline=excluded.deadline, jobId=coalesce(requests.jobId,excluded.jobId)
      WHERE requests.result IS NULL AND requests.digest=excluded.digest AND requests.deadline<=?`,
      )
      .bind(
        ...key,
        hash,
        now,
        claim,
        now + 120000,
        randomUUID(),
        user.id,
        now - 60000,
        operation,
        nonce,
        now,
      ),
    database
      .prepare(
        "SELECT digest,result,claim,jobId FROM requests WHERE owner=? AND operation=? AND nonce=?",
      )
      .bind(...key),
  ]);
  const row = existing.results[0];
  insist(row, 429, "rate", "请求过于频繁，请稍后重试");
  insist(row.digest === hash, 409, "idempotency", "重复请求内容不同");
  if (row.result) return JSON.parse(row.result);
  insist(row.claim === claim, 409, "idempotency", "重复请求仍在处理");
  const finish = database.prepare(
    "UPDATE requests SET result=?,deadline=0 WHERE owner=? AND operation=? AND nonce=? AND claim=? AND result IS NULL",
  );
  try {
    const result = await run(row.jobId);
    const saved = await finish
      .bind(JSON.stringify(result), ...key, claim)
      .run();
    insist(saved.meta.changes, 409, "idempotency", "请求已由其他任务接管");
    return result;
  } catch (error) {
    await finish.bind(null, ...key, claim).run();
    throw error;
  }
}
