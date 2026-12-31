import NextAuth from "next-auth";
import GitHub from "next-auth/providers/github";
import { randomUUID } from "node:crypto";
import { actor, insist } from "./lib/policy";
import { db } from "./lib/store";

export const configured = Boolean(
  process.env.AUTH_GITHUB_ID &&
  process.env.AUTH_GITHUB_SECRET &&
  process.env.AUTH_SECRET &&
  process.env.AUTH_URL &&
  ["test", "production"].includes(process.env.PORTAL_ENV ?? ""),
);
const lifetime = 8 * 3600;
export const { handlers, auth, signIn, signOut } = NextAuth({
  providers: [GitHub({ authorization: { params: { scope: "read:user" } } })],
  session: { strategy: "jwt", maxAge: lifetime },
  callbacks: {
    signIn: () => configured,
    async jwt({ token, account }) {
      if (account) {
        const owner = actor(account.providerAccountId, Date.now());
        token.sub = owner.id;
        token.sid = randomUUID();
        token.loginTime = owner.issued;
        const database = db();
        await database.batch([
          database
            .prepare("DELETE FROM sessions WHERE expires<=?")
            .bind(Date.now()),
          database
            .prepare("INSERT INTO sessions VALUES(?,?,?)")
            .bind(token.sid, owner.id, owner.issued + lifetime * 1000),
        ]);
      }
      return token;
    },
    async session({ session, token }) {
      session.user.id = String(token.sub);
      return {
        ...session,
        sid: String(token.sid),
        issued: Number(token.loginTime),
      };
    },
  },
  events: {
    async signOut(event) {
      if ("token" in event && event.token?.sid)
        await db()
          .prepare("DELETE FROM sessions WHERE id=?")
          .bind(String(event.token.sid))
          .run();
    },
  },
});
export async function viewer() {
  if (!configured) return null;
  const session = (await auth()) as {
    user: { id: string; name?: string };
    sid: string;
    issued: number;
  } | null;
  if (!session) return null;
  const result = await db()
    .prepare("SELECT owner FROM sessions WHERE id=? AND owner=? AND expires>?")
    .bind(session.sid, session.user.id, Date.now())
    .first();
  return result
    ? { ...actor(session.user.id, session.issued), name: session.user.name }
    : null;
}
export async function requireUser() {
  const user = await viewer();
  insist(user, 401, "login", "请先登录 GitHub");
  return user;
}
