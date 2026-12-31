import Link from "next/link";
import { ArrowUpRight, ShieldCheck, LogOut, LogIn } from "lucide-react";
import { configured, signIn, signOut, viewer } from "@/auth";
import { projectURL } from "@/lib/github";
import "./portal.css";

export const dynamic = "force-dynamic";
export const metadata = {
  title: "Defilade · 模组中心",
  description: "浏览和投稿 Defilade 的 DFL、DefiladeSE 模组。",
};
function Login() {
  if (!configured) return <span className="pill">登录未配置</span>;
  return (
    <form
      action={async () => {
        "use server";
        await signIn("github", { redirectTo: "/dashboard" });
      }}
    >
      <button className="outline">
        <LogIn size={16} />
        GitHub 登录
      </button>
    </form>
  );
}
export default async function Layout({
  children,
}: {
  children: React.ReactNode;
}) {
  const user = await viewer();
  return (
    <html lang="zh-CN">
      <body>
        <header>
          <div className="wrap bar">
            <Link className="brand" href="/">
              <svg width="36" height="36" viewBox="0 0 36 36" aria-hidden>
                <path
                  fill="currentColor"
                  d="M2 4h19l13 14-13 14H2l5-6h11l8-8-8-8H7zM3 14h12l4 4-4 4H3l4-4z"
                />
              </svg>
              DEFILADE <small>MODS</small>
            </Link>
            <nav>
              <Link href="/mods">模组目录</Link>
              <Link href="/submit">投稿</Link>
              <Link href="/dashboard">我的投稿</Link>
              {user?.admin && <Link href="/admin/reviews">维护后台</Link>}
            </nav>
            <div className="account">
              {user ? (
                <form
                  action={async () => {
                    "use server";
                    await signOut({ redirectTo: "/" });
                  }}
                >
                  <button className="outline">
                    {user.name || user.id}
                    <LogOut size={15} />
                  </button>
                </form>
              ) : (
                <Login />
              )}
            </div>
          </div>
        </header>
        <main className="wrap">{children}</main>
        <footer className="wrap">
          <span>
            <ShieldCheck size={17} />
            仅安装来自可信作者的模组
          </span>
          <a
            href={
              projectURL +
              "/blob/main/docs/mod-registry-docs/07-package-spec.md"
            }
          >
            打包规范 <ArrowUpRight size={15} />
          </a>
          <a href={projectURL}>
            GitHub <ArrowUpRight size={15} />
          </a>
        </footer>
      </body>
    </html>
  );
}
