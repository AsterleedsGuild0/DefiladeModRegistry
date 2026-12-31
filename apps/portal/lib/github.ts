import { Octokit } from "@octokit/rest";
import { createAppAuth } from "@octokit/auth-app";
import { parse } from "yaml";
import { z } from "zod";
import {
  env,
  insist,
  githubRepo,
  MAX,
  type Actor,
  type metadata,
} from "./policy";
import { digest, type Job } from "./store";

const project = { owner: "AsterleedsGuild0", repo: "DefiladeModRegistry" };
export const projectURL = `https://github.com/${project.owner}/${project.repo}`;
function app(prefix = "SUBMISSION") {
  return new Octokit({
    authStrategy: createAppAuth,
    auth: {
      appId: env(prefix + "_APP_ID"),
      installationId: env(prefix + "_INSTALLATION_ID"),
      privateKey: Buffer.from(
        env(prefix + "_APP_KEY_B64"),
        "base64",
      ).toString(),
    },
    request: { timeout: 12000 },
    log: { debug() {}, info() {}, warn() {}, error() {} },
  });
}
export async function discover(input: string) {
  const coords = githubRepo(input);
  const client = new Octokit({ request: { timeout: 10000 } });
  const repo = (await client.repos.get(coords)).data;
  insist(
    !repo.private && !repo.archived,
    400,
    "repository",
    "需要可访问的公开仓库",
  );
  const release = (await client.repos.getLatestRelease(coords)).data;
  const files = release.assets.filter(
    (a) =>
      /^[\w.-]+\.zip$/i.test(a.name) &&
      a.size > 0 &&
      a.size <= MAX &&
      a.state === "uploaded",
  );
  insist(
    files.length === 1,
    400,
    "asset",
    "最新稳定版需要唯一 ZIP 附件；也可以改为本地上传",
  );
  const file = files[0];
  return {
    type: "github",
    repositoryId: repo.id,
    repo: repo.full_name,
    assetId: file.id,
    filename: file.name,
    size: file.size,
    name: repo.name,
    author: repo.owner.login,
    description: repo.description || "",
  };
}
export async function dispatch(job: Job) {
  const { type, repositoryId, repo, assetId, size, sha256 } = job.data;
  const environment = z.enum(["test", "production"]).parse(env("PORTAL_ENV"));
  await app("TASK").actions.createWorkflowDispatch({
    ...project,
    ref: "main",
    workflow_id: "portal-candidate.yml",
    inputs: {
      environment,
      candidate: JSON.stringify({
        id: job.id,
        owner: job.owner,
        type: type === "nexus" ? "local" : type,
        repositoryId,
        repo,
        assetId,
        size,
        sha256,
      }),
    },
  });
}
export function assertAuthor(
  user: Actor,
  record: { ownerGithubIds: number[]; loader: string; pluginId: string },
  loader: string,
  pluginId: string,
) {
  insist(
    record.ownerGithubIds.includes(Number(user.id)),
    403,
    "author",
    "你不是此模组的登记作者",
  );
  insist(
    record.loader === loader && record.pluginId === pluginId,
    409,
    "identity",
    "加载器或原生 ID 与登记记录不符",
  );
}
async function branch(client: Octokit) {
  const head = (await client.git.getRef({ ...project, ref: "heads/main" })).data
    .object.sha;
  const tree = (
    await client.git.getTree({ ...project, tree_sha: head, recursive: "true" })
  ).data;
  insist(!tree.truncated, 503, "tree", "仓库索引过大，请联系维护者");
  return { head, baseTree: tree.sha, tree: tree.tree };
}
async function propose(
  client: Octokit,
  head: string,
  baseTree: string,
  id: string,
  path: string,
  content: unknown,
  title: string,
  body: string,
) {
  const ref = "portal/" + id;
  const tree = (
    await client.git.createTree({
      ...project,
      base_tree: baseTree,
      tree: [
        {
          path,
          mode: "100644",
          type: "blob",
          content: JSON.stringify(content, null, 2) + "\n",
        },
      ],
    })
  ).data;
  const commit = (
    await client.git.createCommit({
      ...project,
      tree: tree.sha,
      parents: [head],
      message: title,
    })
  ).data;
  await client.git.createRef({
    ...project,
    ref: "refs/heads/" + ref,
    sha: commit.sha,
  });
  const pr = (
    await client.pulls.create({
      ...project,
      head: ref,
      base: "main",
      title,
      body,
    })
  ).data;
  return { url: pr.html_url, pr: pr.number, commit: commit.sha };
}
export async function submitPR(
  user: Actor,
  id: string,
  meta: z.infer<typeof metadata>,
  candidate: Job,
) {
  const client = app(),
    { head, baseTree, tree } = await branch(client);
  const d = candidate.data;
  const existing = tree.filter(
    (x) =>
      x.path?.startsWith("registry/sources/") &&
      [meta.modId + ".json", meta.modId + ".yaml"].includes(
        x.path.split("/").pop()!,
      ),
  );
  insist(existing.length <= 1, 409, "collision", "重名登记记录");
  const source =
    d.type === "github"
      ? {
          type: "github",
          repositoryId: d.repositoryId,
          url: "https://github.com/" + d.repo,
        }
      : d.type === "nexus"
        ? { type: "nexus", gameDomain: d.gameDomain, modId: d.nexusModId }
        : { type: "local" };
  const path =
    existing[0]?.path || `registry/sources/${d.type}/${meta.modId}.json`;
  let record: Record<string, unknown> = {
    schemaVersion: 1,
    loader: d.loader,
    pluginId: d.pluginId,
    source,
    ownerGithubIds: [Number(user.id)],
    sync: { mode: "author-push", channel: "stable", autoPublish: false },
    permissionRef: "perm-" + digest(meta.modId).slice(0, 32),
  };
  if (existing.length) {
    const blob = (
      await client.git.getBlob({ ...project, file_sha: existing[0].sha! })
    ).data;
    const previous = parse(Buffer.from(blob.content, "base64").toString(), {
      maxAliasCount: 0,
    });
    assertAuthor(user, previous, String(d.loader), String(d.pluginId));
    insist(
      previous.source.type === d.type &&
        previous.source.repositoryId === d.repositoryId &&
        (d.type !== "nexus" ||
          (previous.source.gameDomain === d.gameDomain &&
            previous.source.modId === d.nexusModId)),
      409,
      "source",
      "变更来源需要联系维护者",
    );
    record = previous;
  }
  const evidence = {
    candidateId: candidate.id,
    submittedBy: Number(user.id),
    version: d.version,
    sha256: d.sha256,
    size: d.size,
    reportHash: d.reportHash,
    assetId: d.assetId,
    fileId: d.fileId,
    sourceUrl: d.sourceUrl,
    verifiedMetadata: d.verifiedMetadata,
    permissionClaim: true,
  };
  return propose(
    client,
    head,
    baseTree,
    id,
    path,
    { ...record, ...meta, submission: evidence },
    `投稿：${meta.modId} ${d.version}`,
    `GitHub 用户 ID：${user.id}\n\n候选：${candidate.id}\n\nSHA256：${d.sha256}\n\n作者声明有再分发权；须由维护者独立核验授权并按 M3 审批。`,
  );
}
export async function reviewPR(j: Job, approve: boolean, actor: string) {
  const client = app(),
    pull_number = Number(j.data.pr);
  const pr = (await client.pulls.get({ ...project, pull_number })).data;
  insist(
    pr.state === "open" && pr.head.sha === j.data.commit,
    409,
    "changed",
    "PR 已发生变化，请重新核对",
  );
  await client.issues.createComment({
    ...project,
    issue_number: pull_number,
    body: `门户初审：${approve ? "通过，等待独立发布审批" : "退回"} · 维护者 ID ${actor} · ${pr.head.sha}`,
  });
  if (!approve)
    await client.pulls.update({ ...project, pull_number, state: "closed" });
}
export async function syncRepo(mid: string) {
  const client = app(),
    { tree } = await branch(client);
  const record = tree.find(
    (x) =>
      x.path === `registry/sources/github/${mid}.json` ||
      x.path === `registry/sources/github/${mid}.yaml`,
  );
  insist(record?.sha, 404, "source", "未找到已登记的 GitHub 来源");
  const blob = (await client.git.getBlob({ ...project, file_sha: record.sha }))
    .data;
  const previous = parse(Buffer.from(blob.content, "base64").toString(), {
    maxAliasCount: 0,
  });
  insist(previous.sync.mode !== "disabled", 409, "disabled", "同步已停用");
  const source = await discover(previous.source.url);
  insist(
    source.repositoryId === previous.source.repositoryId,
    409,
    "repository",
    "仓库身份已改变",
  );
  return source;
}
export async function revokePR(id: string, record: unknown) {
  const client = app("TASK"),
    { head, baseTree } = await branch(client);
  return propose(
    client,
    head,
    baseTree,
    id,
    `registry/revocations/${id}.json`,
    record,
    "请求撤销社区发布",
    "撤销申请，须维护者核验后合并并按 M3 发布。",
  );
}
