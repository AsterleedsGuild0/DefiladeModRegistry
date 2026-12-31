import { z } from "zod";
import { insist } from "./policy";

export function nexusSource(input: string) {
  const parts =
    /^https:\/\/(?:www\.)?nexusmods\.com\/([a-z0-9_-]{1,80})\/mods\/([1-9]\d{0,14})\/?(?:\?tab=files)?$/.exec(
      input.trim(),
    );
  insist(parts, 400, "nexus", "请输入 Nexus Mods 模组主页地址");
  const gameDomain = parts[1],
    modId = Number(parts[2]);
  return {
    type: "nexus",
    gameDomain,
    modId,
    url: `https://www.nexusmods.com/${gameDomain}/mods/${modId}`,
  };
}

const numericId = z.number().int().positive();
const info = z.object({
  mod_id: numericId,
  domain_name: z.string(),
  name: z.string().trim().min(1).max(100),
  author: z.string().trim().min(1).max(100),
  summary: z.string().max(2000).nullish(),
  available: z.literal(true),
});
const mainFiles = z.object({
  files: z.array(
    z.object({
      file_id: numericId,
      category_name: z.string().nullable(),
      file_name: z.string(),
      is_primary: z.boolean().optional(),
    }),
  ),
});

export async function discoverNexus(url: string, fileId?: number) {
  const source = nexusSource(url);
  const key = process.env.NEXUS_API_KEY?.trim();
  if (
    !key ||
    !process.env.NEXUS_GAME_DOMAINS?.split(",")
      .map((s) => s.trim())
      .includes(source.gameDomain)
  ) {
    insist(fileId, 400, "file", "该游戏未启用元数据查询，请填写 Nexus 文件 ID");
    return { nexus: { ...source, fileId, verifiedMetadata: false } };
  }
  const headers = {
    apikey: key,
    "Application-Name": "DefiladeModRegistry",
    "Application-Version": "1.0.0",
  };
  async function read(suffix: string) {
    const response = await fetch(
      `https://api.nexusmods.com/v1/games/${source.gameDomain}/mods/${source.modId}${suffix}`,
      {
        headers,
        redirect: "error",
        cache: "no-store",
        signal: AbortSignal.timeout(10000),
      },
    );
    insist(response.ok, 503, "nexus", "Nexus 元数据暂不可用");
    return response.json();
  }
  return nexusMetadata(
    source,
    fileId,
    await read(".json"),
    await read("/files.json?category=main"),
  );
}

export function nexusMetadata(
  source: ReturnType<typeof nexusSource>,
  fileId: number | undefined,
  details: unknown,
  listing: unknown,
) {
  const mod = info.parse(details);
  insist(
    mod.mod_id === source.modId && mod.domain_name === source.gameDomain,
    409,
    "nexus",
    "Nexus 来源不匹配",
  );
  const files = mainFiles.parse(listing).files;
  const choices = files.filter(
    (f) =>
      f.category_name === "MAIN" &&
      /\.zip$/i.test(f.file_name) &&
      (fileId ? f.file_id === fileId : f.is_primary),
  );
  insist(
    choices.length === 1,
    400,
    "file",
    "请选择唯一的 Nexus 主文件 ZIP，填写对应文件 ID",
  );
  return {
    nexus: { ...source, fileId: choices[0].file_id, verifiedMetadata: true },
    name: mod.name,
    author: mod.author,
    description: mod.summary ?? "",
  };
}
