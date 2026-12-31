"use client";
import { useState } from "react";
import {
  Search,
  Users,
  Gauge,
  ChartNoAxesCombined,
  Box,
  ArrowUpRight,
} from "lucide-react";
import type { Mod } from "@/lib/catalog";
const icons: Record<string, typeof Box> = {
  dynamic_teams: Users,
  defilade_optimizer: Gauge,
  battle_reports: ChartNoAxesCombined,
};
export default function Browser({ mods, note }: { mods: Mod[]; note: string }) {
  const [q, query] = useState(""),
    [loader, filter] = useState("");
  const list = mods.filter(
    (m) =>
      (!loader || m.loader === loader) &&
      [m.id, m.name, m.author, m.description]
        .join(" ")
        .toLowerCase()
        .includes(q.trim().toLowerCase()),
  );
  return (
    <>
      <section className="tools">
        <div className="tabs">
          {["", "dfl", "se"].map((type, i) => (
            <button
              key={type}
              aria-pressed={loader === type}
              onClick={() => filter(type)}
            >
              {["全部", "DFL", "DefiladeSE"][i]}
            </button>
          ))}
        </div>
        <label className="search">
          <Search size={18} />
          <input
            type="search"
            aria-label="搜索模组"
            placeholder="搜索模组、作者或 ID"
            value={q}
            onChange={(e) => query(e.target.value)}
          />
        </label>
      </section>
      <div className="sectionTitle">
        <h2>
          模组目录 <small>{list.length}</small>
        </h2>
        <small>{note}</small>
      </div>
      <section className="grid">
        {list.map((m) => {
          const Icon = icons[m.id] || Box;
          return (
            <article key={(m.official ? "builtin:" : "") + m.id}>
              <div className="row">
                <span className={"emblem " + (m.official ? m.id : "")}>
                  <Icon size={25} />
                </span>
                <div>
                  <h3>{m.name}</h3>
                  <small>{m.author}</small>
                </div>
              </div>
              <p>{m.description}</p>
              <div className="row tags">
                <span className="pill">
                  {m.loader === "dfl" ? "DFL" : "DefiladeSE"}
                </span>
                <small>{m.official ? "内置官方源" : m.version}</small>
                {m.url && (
                  <a href={m.url} target="_blank" rel="noreferrer">
                    项目主页
                    <ArrowUpRight size={15} />
                  </a>
                )}
              </div>
            </article>
          );
        })}
      </section>
      {!list.length && (
        <div className="panel center">
          <p>没有匹配的模组</p>
          <button
            onClick={() => {
              filter("");
              query("");
            }}
          >
            清除筛选
          </button>
        </div>
      )}
    </>
  );
}
