import { z } from "zod";
import { hash, modId } from "./policy";
import { digest } from "./store";

export type Mod = {
  id: string;
  name: string;
  loader: "dfl" | "se";
  author: string;
  description: string;
  url?: string;
  version?: string;
  official?: boolean;
};
export const manager =
  "https://github.com/AsterleedsGuild0/DefiladeBundle/releases";
const builtins: Mod[] = [
  [
    "dynamic_teams",
    "多人扩容",
    "DefiladeMutiPlayer",
    "扩展多人对战的队伍容量，让更多玩家加入同一场战斗。",
  ],
  [
    "defilade_optimizer",
    "性能优化",
    "DefiladeOptimizer",
    "按需调整画质和运行性能，改善大规模战斗时的游戏体验。",
  ],
  [
    "battle_reports",
    "战报分析",
    "Defilade-AAR",
    "查看战斗记录和对局数据，复盘战场上的关键决策。",
  ],
].map(([id, name, repo, description]) => ({
  id,
  name,
  loader: "dfl",
  author: "AsterleedsGuild0",
  official: true,
  description,
  url: `https://github.com/AsterleedsGuild0/${repo}`,
}));
const header = z.object({
  schemaVersion: z.literal(1),
  registryId: z.literal("official-community"),
  revision: z.number().int().positive(),
});
const index = header.extend({
  expiresAt: z.iso.datetime({ offset: true }),
  catalog: z.object({
    size: z.number().int().positive(),
    sha256: hash,
    path: z.string(),
  }),
});
const catalog = header.extend({
  mods: z.array(
    z.object({
      modId,
      loader: z.enum(["dfl", "se"]),
      name: z.string(),
      description: z.string().optional(),
      author: z.string(),
      sourceUrl: z.url({ protocol: /^https$/ }).optional(),
      latest: z
        .object({ version: z.string(), releaseId: z.string(), sha256: hash })
        .nullable(),
    }),
  ),
  revocations: z.array(
    z.object({
      scope: z.enum(["hash", "release"]),
      sha256: hash.optional(),
      modId: modId.optional(),
      releaseId: z.string().optional(),
    }),
  ),
});
// Display only: no installation links or client trust data are derived here.
export async function directory() {
  const base = process.env.REGISTRY_URL?.replace(/\/$/, "");
  if (!base) return { mods: builtins, note: "社区目录尚未接入" };
  async function fetchFile(path: string) {
    const r = await fetch(`${base}/${path}`, {
      next: { revalidate: 60 },
      signal: AbortSignal.timeout(6000),
      redirect: "error",
    });
    if (!r.ok || Number(r.headers.get("content-length")) > 8388608)
      throw Error("response");
    return Buffer.from(await r.arrayBuffer());
  }
  try {
    if (new URL(base).protocol !== "https:") throw Error("HTTPS required");
    const rev = z
      .number()
      .int()
      .positive()
      .parse(
        JSON.parse((await fetchFile("metadata/timestamp.json")).toString())
          .signed.version,
      );
    const prefix = `revisions/${rev}/`,
      idx = index.parse(
        JSON.parse((await fetchFile(prefix + "targets/index.json")).toString()),
      );
    if (
      idx.revision !== rev ||
      Date.parse(idx.expiresAt) <= Date.now() ||
      idx.catalog.path !== `snapshots/${rev}/catalog.json`
    )
      throw Error("stale");
    const bytes = await fetchFile(prefix + idx.catalog.path);
    if (
      idx.catalog.size !== bytes.length ||
      idx.catalog.sha256 !== digest(bytes)
    )
      throw Error("catalog");
    const data = catalog.parse(JSON.parse(bytes.toString()));
    if (data.revision !== rev) throw Error("revision");
    const mods = [...builtins];
    for (const m of data.mods) {
      const r = m.latest;
      if (
        !r ||
        data.revocations.some((b) =>
          b.scope === "hash"
            ? b.sha256 === r.sha256
            : b.modId === m.modId && b.releaseId === r.releaseId,
        )
      )
        continue;
      mods.push({
        id: m.modId,
        loader: m.loader,
        name: m.name,
        description: m.description || "",
        version: r.version,
        url: m.sourceUrl,
        author: m.author,
      });
    }
    return { mods, note: `社区目录 r${rev}` };
  } catch {
    return { mods: builtins, note: "社区目录暂不可用" };
  }
}
