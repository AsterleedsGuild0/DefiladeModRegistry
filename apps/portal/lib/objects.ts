import { createPublicKey, verify } from "node:crypto";
import { AwsV4Signer } from "aws4fetch";
import { getCloudflareContext } from "@opennextjs/cloudflare";
import { z } from "zod";
import { env, insist, hash, MAX } from "./policy";
import { digest, transition, type Job } from "./store";
import { dispatch, reconcile } from "./github";

function object(j: Job) {
  return `uploads/${j.owner}/${j.id}.zip`;
}
export async function signUpload(j: Job) {
  const account = z
    .string()
    .regex(/^[a-f0-9]{32}$/)
    .parse(env("R2_ACCOUNT_ID"));
  const signer = new AwsV4Signer({
    url: `https://${account}.r2.cloudflarestorage.com/${env("PORTAL_BUCKET")}/${object(j)}?X-Amz-Expires=600`,
    service: "s3",
    region: "auto",
    method: "PUT",
    headers: {
      "content-type": "application/zip",
      "content-length": String(j.bytes),
    },
    allHeaders: true,
    signQuery: true,
    accessKeyId: env("PORTAL_R2_ACCESS_KEY_ID"),
    secretAccessKey: env("PORTAL_R2_SECRET_ACCESS_KEY"),
  });
  return {
    putUrl: (await signer.sign()).url.href,
    uploadId: j.id,
    expiresAt: new Date(j.created + 600000).toISOString(),
  };
}
export async function enqueue(j: Job) {
  if (["queued", "scanning", "ready"].includes(j.status))
    return { jobId: j.id, status: j.status };
  insist(
    j.status === "pending" || j.status === "uploading",
    409,
    "state",
    "任务已结束",
  );
  if (j.kind === "upload") {
    insist(
      j.status === "uploading" && Date.now() - j.created < 600000,
      409,
      "expired",
      "上传已过期或已提交",
    );
    const bucket = getCloudflareContext().env.INTAKE;
    const head = await bucket.head(object(j));
    insist(head, 409, "missing", "尚未收到上传文件");
    if (head.size !== j.bytes) {
      await transition(j, "failed");
      await bucket.delete(object(j));
      insist(false, 413, "length", "上传大小不符");
    }
  }
  const queued = await transition(j, "queued", {
    ...j.data,
    queuedAt: Date.now(),
  });
  try {
    if (j.data.type === "github") {
      const budget = await getCloudflareContext().env.INTAKE.get(
        "maintenance/budget.json",
      );
      if (budget)
        insist(
          (await budget.json<{ paused: boolean }>()).paused === false,
          503,
          "budget",
          "存储预算已达上限，GitHub 镜像暂时停用",
        );
    }
    await dispatch(queued);
  } catch (e) {
    await transition(queued, "failed");
    throw e;
  }
  return { jobId: j.id, status: "queued" };
}
const resultSchema = z
  .object({
    id: z.string().uuid(),
    owner: z.string(),
    assetId: z.number().int().optional(),
    repositoryId: z.number().int().optional(),
    status: z.enum(["ready", "failed"]),
    sha256: hash.optional(),
    size: z.number().int().positive().max(MAX).optional(),
    loader: z.enum(["se", "dfl"]).optional(),
    pluginId: z
      .string()
      .regex(/^[\w.-]{1,80}$/)
      .optional(),
    version: z
      .string()
      .regex(/^v\d+\.\d+\.\d+$/)
      .optional(),
    warnings: z.array(z.string().regex(/^\w+$/)).max(256).optional(),
  })
  .strict();
export function verifiedResult(j: Job, raw: Buffer, publicKey: string) {
  const data = JSON.parse(raw.toString("utf8"));
  const key = createPublicKey({
    format: "der",
    type: "spki",
    key: Buffer.concat([
      Buffer.from("302a300506032b6570032100", "hex"),
      Buffer.from(publicKey, "base64"),
    ]),
  });
  insist(
    verify(
      null,
      Buffer.from(JSON.stringify(data.report)),
      key,
      Buffer.from(data.signature, "base64"),
    ),
    409,
    "signature",
    "扫描签名无效",
  );
  const r = resultSchema.parse(data.report);
  insist(
    r.id === j.id &&
      r.owner === j.owner &&
      r.repositoryId === j.data.repositoryId &&
      r.assetId === j.data.assetId,
    409,
    "binding",
    "扫描报告归属不符",
  );
  if (r.status === "ready")
    insist(
      r.loader &&
        r.pluginId &&
        r.version &&
        r.sha256 &&
        r.size === j.data.size &&
        (!j.data.sha256 || j.data.sha256 === r.sha256),
      409,
      "artifact",
      "附件与报告不符",
    );
  return { ...r, reportHash: digest(raw) };
}
export async function refresh(j: Job) {
  if (["submission", "revoke"].includes(j.kind)) return reconcile(j);
  const now = Date.now();
  if (j.status === "ready")
    return now - Number(j.data.readyAt ?? j.created) >= 3 * 86400000
      ? transition(j, "expired")
      : j;
  if (!["queued", "scanning"].includes(j.status)) return j;
  const bucket = getCloudflareContext().env.INTAKE;
  const response = await bucket.get(`results/${j.id}.json`);
  if (!response) {
    if (j.data.startedAt)
      return now - Number(j.data.startedAt) >= 3600000
        ? transition(j, "failed")
        : j;
    const marker = await bucket.head(`started/${j.id}`);
    if (marker) {
      const startedAt = marker.uploaded.getTime();
      return transition(j, now - startedAt >= 3600000 ? "failed" : "scanning", {
        ...j.data,
        startedAt,
      });
    }
    return now - Number(j.data.queuedAt ?? j.created) >= 4 * 86400000
      ? transition(j, "failed")
      : j;
  }
  insist(response.size && response.size < 65536, 409, "report", "无效扫描结果");
  const data = verifiedResult(
    j,
    Buffer.from(await response.arrayBuffer()),
    env("SCAN_PUBLIC_B64"),
  );
  const readyAt = response.uploaded.getTime();
  const expired = data.status === "ready" && now - readyAt >= 3 * 86400000;
  return transition(j, expired ? "expired" : data.status, {
    ...j.data,
    ...data,
    readyAt,
  });
}
