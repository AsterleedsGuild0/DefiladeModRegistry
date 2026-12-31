import Link from "next/link";
import { Download, Plus } from "lucide-react";
import { directory, manager } from "@/lib/catalog";
import Browser from "./browser";
export default async function Home() {
  const { mods, note } = await directory();
  return (
    <>
      <section className="hero">
        <div className="eyebrow">
          <i /> DEFILADE / MOD REGISTRY
        </div>
        <h1>模组中心</h1>
        <p>浏览 DFL 与 DefiladeSE 模组，在管理器中安装和更新。</p>
        <div className="actions">
          <a className="button" href={manager}>
            <Download size={17} />
            下载管理器
          </a>
          <Link className="outline" href="/submit">
            <Plus size={18} />
            提交模组
          </Link>
        </div>
      </section>
      <Browser mods={mods} note={note} />
    </>
  );
}
