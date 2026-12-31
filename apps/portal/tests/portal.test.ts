import test, { before, after } from "node:test";
import { readFileSync, readdirSync } from "node:fs";
import { getPlatformProxy } from "wrangler";
import assert from "node:assert/strict";
import { generateKeyPairSync, sign, randomUUID } from "node:crypto";
import { db, start, getJob, transition, once } from "../lib/store";
import { actor, admin, checkWrite, githubRepo, MAX } from "../lib/policy";
import { assertAuthor, recordPull, selectAsset } from "../lib/github";
import { discoverNexus, nexusSource, nexusMetadata } from "../lib/nexus";
import { verifiedResult, enqueue, signUpload, refresh } from "../lib/objects";

let platform: Awaited<ReturnType<typeof getPlatformProxy<CloudflareEnv>>>;
const context = Symbol.for("__cloudflare-context__");
before(async () => {
  platform = await getPlatformProxy<CloudflareEnv>({
    persist: false,
    remoteBindings: false,
    envFiles: [],
  });
  Reflect.set(globalThis, context, platform);
  for (const file of readdirSync("migrations")
    .filter((f) => f.endsWith(".sql"))
    .sort())
    await db().exec(readFileSync("migrations/" + file, "utf8").trim());
});
process.env.PORTAL_ADMIN_IDS = "3";
const user = actor("1", Date.now()),
  other = actor("2", Date.now()),
  maintainer = actor("3", Date.now());
after(async () => {
  Reflect.deleteProperty(globalThis, context);
  await platform?.dispose();
});

test("only an owner can modify their job and registration; review requires an independent recent login", async () => {
  const item = await start(user, "github", "pending", {});
  await assert.rejects(getJob(item.id, other), /无权/);
  await assert.rejects(getJob(item.id, maintainer, false), /无权/);
  assert.equal((await getJob(item.id, maintainer)).owner, "1");
  assert.throws(
    () =>
      assertAuthor(
        other,
        { ownerGithubIds: [1], loader: "se", pluginId: "abc" },
        "se",
        "abc",
      ),
    /登记作者/,
  );
  assert.throws(() => admin(user), /维护者/);
  assert.throws(() => admin(maintainer, "3"), /维护者/);
  assert.throws(() => admin(actor("3", 0)), /重新登录/);
  await transition(item, "scanning");
  await assert.rejects(transition(item, "ready"), /已改变/);
});
test("quota prevents overbooking, releases failed reservations and limits daily volume", async () => {
  const create = () => start(user, "upload", "uploading", {}, MAX);
  const first = await create(),
    second = await create();
  await assert.rejects(create(), /最多/);
  await transition(first, "failed");
  await transition(second, "ready");
  for (let i = 0; i < 3; i++) await transition(await create(), "ready");
  await assert.rejects(create(), /256 MiB/);
  await assert.rejects(
    start(other, "upload", "uploading", {}, MAX + 1),
    /64 MiB/,
  );
});
test("identical writes are replayed, changed payloads conflict and keys are user scoped", async () => {
  const k = randomUUID();
  let calls = 0;
  const write = (who = other, body = "a") =>
    once(who, "submit", k, body, async () => ({ counter: ++calls }));
  assert.deepEqual(await write(), await write());
  await assert.rejects(write(other, "b"), /重复/);
  assert.equal((await write(user)).counter, 2);
});
test("failed claims retry on the same job and stale writers cannot overwrite a takeover", async () => {
  const key = randomUUID();
  const claim = (run: (id: string) => Promise<unknown>) =>
    once(user, "retry", key, "payload", run);
  let first = "";
  await assert.rejects(
    claim(async (id) => {
      first = id;
      throw Error("upstream unavailable");
    }),
    /unavailable/,
  );
  await assert.rejects(
    once(user, "retry", key, "other", async () => 0),
    /内容不同/,
  );
  await assert.rejects(
    claim(async (id) => {
      assert.equal(id, first);
      await assert.rejects(
        claim(async () => 0),
        /仍在处理/,
      );
      await db()
        .prepare("UPDATE requests SET deadline=0 WHERE nonce=?")
        .bind(key)
        .run();
      assert.equal(await claim(async (newId) => newId), first);
      return "stale";
    }),
    /接管/,
  );
  assert.equal(await claim(async () => "wrong"), first);
});
test("D1 serializes simultaneous reservations and duplicate submissions", async () => {
  const author = actor("4", Date.now());
  const uploads = await Promise.allSettled(
    Array.from({ length: 3 }, () =>
      start(author, "upload", "uploading", {}, MAX),
    ),
  );
  assert.equal(uploads.filter((r) => r.status === "fulfilled").length, 2);
  const submit = (parent: string) =>
    start(author, "submission", "creating", { modId: "demo" }, 0, parent);
  const draft = await submit("first");
  await assert.rejects(submit("second"), /已有待处理/);
  await transition(draft, "failed");
  assert.equal((await submit("first")).status, "creating");
});
test("a queued job has its own deadline and scanner time starts at the R2 signal", async () => {
  const author = actor("17", Date.now());
  const queued = await start(author, "github", "queued", {
    queuedAt: Date.now() - 2 * 3600000,
  });
  assert.equal((await refresh(queued)).status, "queued");
  await platform.env.INTAKE.put(`started/${queued.id}`, "started");
  const scanning = await refresh(queued);
  assert.equal(scanning.status, "scanning");
  const stalled = await start(author, "github", "scanning", {
    startedAt: Date.now() - 3600000,
  });
  assert.equal((await refresh(stalled)).status, "failed");
  const lost = await start(author, "github", "queued", {
    queuedAt: Date.now() - 4 * 86400000,
  });
  assert.equal((await refresh(lost)).status, "failed");
});

test("same candidate resumes its pinned PR and reconciles closure without another submission", async () => {
  const author = actor("18", Date.now());
  const submit = () =>
    start(
      author,
      "submission",
      "creating",
      { modId: "resume.demo" },
      0,
      "scan-18",
    );
  const first = await submit();
  await transition(first, "proposing", { ...first.data, commit: "abc" });
  const retry = await submit();
  assert.equal(retry.id, first.id);
  const pull = {
    number: 19,
    html_url: "https://github.com/org/repo/pull/19",
    state: "open",
    merged_at: null,
    head: { sha: "abc" },
  };
  await assert.rejects(
    recordPull(retry, { ...pull, head: { sha: "changed" } }),
    /变化/,
  );
  const saved = await recordPull(retry, pull);
  assert.equal(saved.status, "review");
  assert.equal((await submit()).data.pr, 19);
  assert.equal(
    (
      await recordPull(saved, {
        ...pull,
        state: "closed",
        merged_at: "2026-12-01",
      })
    ).status,
    "merged",
  );
});

test("registered asset glob selects one stable uploaded ZIP, not symbols or oversized files", () => {
  const zip = { name: "mod-win.zip", id: 9, size: MAX, state: "uploaded" };
  const release = {
    draft: false,
    prerelease: false,
    assets: [zip, { ...zip, id: 10, name: "symbols.zip" }],
  };
  assert.equal(selectAsset(release, "mod-*.zip").id, 9);
  assert.throws(() => selectAsset(release), /唯一/);
  assert.throws(() => selectAsset(release, "MOD-*.zip"), /唯一/);
  assert.throws(
    () => selectAsset({ ...release, prerelease: true }, "mod-*.zip"),
    /稳定版/,
  );
  assert.throws(
    () => selectAsset({ ...release, assets: [{ ...zip, size: MAX + 1 }] }),
    /唯一/,
  );
  assert.throws(
    () => selectAsset({ ...release, assets: [{ ...zip, state: "new" }] }),
    /唯一/,
  );
});
test("expired candidates cannot be submitted, active reviews keep their status", async () => {
  const author = actor("7", Date.now());
  for (const status of ["ready", "review"]) {
    const job = await start(
      author,
      status === "review" ? "submission" : "github",
      status,
      {},
    );
    const created = Date.now() - 3 * 86400000;
    await db()
      .prepare("UPDATE jobs SET created=? WHERE id=?")
      .bind(created, job.id)
      .run();
    await refresh(await getJob(job.id, author));
    assert.equal(
      (await getJob(job.id, author)).status,
      status === "review" ? "review" : "expired",
    );
  }
});
test("mirror budget blocks GitHub dispatch without consuming an upload slot", async () => {
  const key = "maintenance/budget.json";
  const author = actor("6", Date.now());
  const item = await start(author, "github", "pending", { type: "github" });
  await platform.env.INTAKE.put(key, JSON.stringify({ paused: true }));
  try {
    await assert.rejects(enqueue(item), /存储预算/);
    assert.equal((await getJob(item.id, author)).status, "failed");
    assert.equal(
      (await start(author, "upload", "uploading", {}, MAX)).status,
      "uploading",
    );
  } finally {
    await platform.env.INTAKE.delete(key);
  }
});
test("R2 upload signs size and type and removes a mismatched object", async () => {
  const j = await start(actor("5", Date.now()), "upload", "uploading", {}, 10);
  const key = `uploads/${j.owner}/${j.id}.zip`;
  const bucket = platform.env.INTAKE;
  Object.assign(process.env, {
    R2_ACCOUNT_ID: "a".repeat(32),
    PORTAL_BUCKET: "local-intake",
    PORTAL_R2_ACCESS_KEY_ID: randomUUID(),
    PORTAL_R2_SECRET_ACCESS_KEY: randomUUID(),
  });
  const url = new URL((await signUpload(j)).putUrl);
  assert.equal(url.pathname, `/local-intake/${key}`);
  assert.equal(
    url.searchParams.get("X-Amz-SignedHeaders"),
    "content-length;content-type;host",
  );
  assert.equal(url.searchParams.get("X-Amz-Expires"), "600");
  await assert.rejects(enqueue(j), /尚未收到/);
  await bucket.put(key, "short");
  await assert.rejects(enqueue(j), /大小不符/);
  assert.equal(await bucket.head(key), null);
  assert.equal((await getJob(j.id, actor("5", Date.now()))).status, "failed");
});
test("Nexus manual mode requires an explicit file and rejects foreign links", async () => {
  const url = "https://www.nexusmods.com/example/mods/123?tab=files";
  delete process.env.NEXUS_GAME_DOMAINS;
  await assert.rejects(discoverNexus(url), /文件 ID/);
  assert.deepEqual((await discoverNexus(url, 456)).nexus, {
    type: "nexus",
    gameDomain: "example",
    modId: 123,
    fileId: 456,
    verifiedMetadata: false,
    url: url.split("?")[0],
  });
  for (const bad of [
    "https://nexusmods.com.evil/game/mods/1",
    "https://nexusmods.com/../mods/1",
    "https://nexusmods.com/example/mods/1?key=secret",
  ])
    assert.throws(() => nexusSource(bad), /主页/);
});
test("Nexus metadata only selects a matching main ZIP", () => {
  const source = nexusSource("https://nexusmods.com/example/mods/123");
  const mod = {
    mod_id: 123,
    domain_name: "example",
    name: "Mod",
    author: "Author",
    available: true,
  };
  const main = {
    file_id: 3,
    file_name: "main.zip",
    category_name: "MAIN",
    is_primary: true,
  };
  const listing = {
    files: [main, { ...main, file_id: 4, category_name: "OPTIONAL" }],
  };
  const result = nexusMetadata(source, undefined, mod, listing);
  assert.equal(result.author, "Author");
  assert.equal(result.nexus.fileId, 3);
  assert.throws(() => nexusMetadata(source, 4, mod, listing), /主文件/);
  assert.throws(
    () => nexusMetadata(source, 3, { ...mod, mod_id: 234 }, listing),
    /不匹配/,
  );
  assert.throws(
    () =>
      nexusMetadata(source, undefined, mod, {
        files: [main, { ...main, file_id: 9 }],
      }),
    /唯一/,
  );
});
test("rejects off-site requests and noncanonical repository URLs", () => {
  for (const url of [
    "http://github.com/a/b",
    "https://github.com.evil.com/a/b",
    "a/b/../c",
    "a/b?c",
  ])
    assert.throws(() => githubRepo(url));
  assert.deepEqual(githubRepo("https://github.com/one/two"), {
    owner: "one",
    repo: "two",
  });
  assert.throws(
    () =>
      checkWrite(
        new Request("https://a.test", {
          headers: { origin: "https://b.test" },
        }),
        "https://a.test",
      ),
    /来源/,
  );
});
test("rejects valid signatures for other uploads or changed content", async () => {
  const { publicKey, privateKey } = generateKeyPairSync("ed25519");
  const key = publicKey
    .export({ type: "spki", format: "der" })
    .subarray(-32)
    .toString("base64");
  const file = { sha256: "a".repeat(64), size: 50 };
  const j = await start(other, "upload", "scanning", file, file.size);
  const report = {
    id: j.id,
    owner: j.owner,
    status: "ready",
    loader: "se",
    pluginId: "abc",
    version: "v1.0.0",
    ...j.data,
  };
  const signature = sign(
    null,
    Buffer.from(JSON.stringify(report)),
    privateKey,
  ).toString("base64");
  const bytes = () => Buffer.from(JSON.stringify({ report, signature }));
  assert.equal(verifiedResult(j, bytes(), key).pluginId, "abc");
  assert.throws(
    () => verifiedResult({ ...j, id: randomUUID() }, bytes(), key),
    /归属/,
  );
  report.version = "v1.1.0";
  assert.throws(() => verifiedResult(j, bytes(), key), /签名/);
});
