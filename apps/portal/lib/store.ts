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
) {
  const id = randomUUID(),
    now = Date.now();
  const database = db();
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
  run: () => Promise<unknown>,
) {
  const now = Date.now(),
    key = [user.id, operation, nonce];
  const database = db(),
    hash = digest(body);
  const [, claim, existing] = await database.batch<{ digest: string; result: string | null }>([
    database
      .prepare("DELETE FROM requests WHERE created<?")
      .bind(now - 86400000),
    database
      .prepare(
        `INSERT INTO requests SELECT ?,?,?,?,?,NULL
      WHERE (SELECT count(*) FROM requests WHERE owner=? AND created>?) < 20
      ON CONFLICT DO NOTHING`,
      )
      .bind(...key, hash, now, user.id, now - 60000),
    database
      .prepare(
        "SELECT digest,result FROM requests WHERE owner=? AND operation=? AND nonce=?",
      )
      .bind(...key),
  ]);
  if (!claim.meta.changes) {
    const row = existing.results[0];
    insist(row, 429, "rate", "请求过于频繁，请稍后重试");
    insist(
      row.digest === hash && row.result,
      409,
      "idempotency",
      "重复请求内容不同或仍在处理",
    );
    return JSON.parse(String(row.result));
  }
  const result = await run();
  await database
    .prepare(
      "UPDATE requests SET result=? WHERE owner=? AND operation=? AND nonce=? AND created=?",
    )
    .bind(JSON.stringify(result), ...key, now)
    .run();
  return result;
}
