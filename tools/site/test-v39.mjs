import worker from "/mnt/project-files/charts/site/members/worker-v39.js";
const kv = new Map();
const KV = { get: async (k, t) => { const v = kv.get(k); return v == null ? null : (t === "json" ? JSON.parse(v) : v); },
  put: async (k, v) => kv.set(k, v), delete: async k => kv.delete(k) };
const PAGE = `<html><head><title>X</title></head><body><header class="wm-header"><nav class="wm-nav"><a href="/">a</a></nav>
    <a class="wm-cta" href="https://join.wisemancap.com">Become a Member</a><div class="wm-menu"><a class="wm-menu-cta" href="x">B</a></div></header>
<main><div class="notes-wrap">x</div></main><script>var FEED = "https://wiseman-si-api.pages.dev/api/notes?limit=200";
 return '<article class="note">' +</script></body></html>`;
const NOTES = { notes: [{ ticker: "CRWD", action: "reiteration", firm: "Freedom", body: "secret body", headline: "CRWD reit", pt_new: 320, published_at: "2026-11-30T18:44:00Z" }] };
let lastFeedKey = null;
globalThis.fetch = async (u, o) => {
  u = String(u);
  if (u.includes("wiseman-si-api")) lastFeedKey = (o && o.headers && o.headers["x-feed-key"]) || null;
  if (u.includes("wiseman-si-api")) return new Response(JSON.stringify(NOTES), { headers: { "content-type": "application/json" } });
  if (u.includes("9bb3283f")) return new Response(PAGE, { headers: { "content-type": "text/html" } });
  if (u.includes("api.stripe.com")) throw new Error("should not call stripe in test mode");
  throw new Error("unexpected fetch " + u);
};
const env = { MEMBERS_KV: KV, SESSION_SECRET: "x".repeat(40), TEST_MODE: "1", TEST_MEMBERS: "member@example.com" };
const H = "https://preview.wiseman-site-6rc.pages.dev";
const req = (p, o = {}) => new Request(H + p, o);
const post = (p, b, c) => req(p, { method: "POST", body: JSON.stringify(b), headers: { "content-type": "application/json", ...(c ? { cookie: c } : {}) } });
let r, d, ok = true;
const check = (name, cond) => { console.log((cond ? "PASS " : "FAIL ") + name); if (!cond) ok = false; };

r = await worker.fetch(req("/notes/"), env); let h = await r.text();
check("visitor notes page has gate", h.includes("Full notes are for members") && h.includes('"/members/api/notes?limit=200"') && h.includes("n.locked"));
check("header link injected", h.includes('class="wm-signin" href="/members/"') && h.includes('<a href="/members/">Member sign in</a>'));
check("notes page private", r.headers.get("cache-control") === "private, no-store");
r = await worker.fetch(req("/members/api/notes"), env); d = await r.json();
check("visitor feed stripped", d.member === false && d.notes[0].ticker === "CRWD" && !d.notes[0].body && !d.notes[0].firm && d.notes[0].locked);
r = await worker.fetch(post("/members/api/send-code", { email: "stranger@example.com" }), env); d = await r.json();
check("non-member gets generic, no code", d.ok && !d.preview_code && !kv.has("code:"));
r = await worker.fetch(post("/members/api/send-code", { email: "bad" }), env);
check("bad email 400", r.status === 400);
r = await worker.fetch(post("/members/api/send-code", { email: " Member@Example.com " }), env); d = await r.json();
check("member gets code (preview)", d.ok && /^\d{6}$/.test(d.preview_code));
const code = d.preview_code;
r = await worker.fetch(post("/members/api/verify", { email: "member@example.com", code: code === "000000" ? "111111" : "000000" }), env); d = await r.json();
check("wrong code rejected", !d.ok && r.status === 400);
r = await worker.fetch(post("/members/api/verify", { email: "member@example.com", code }), env); d = await r.json();
const sc = r.headers.get("set-cookie") || "";
check("right code sets cookie", d.ok && sc.startsWith("__Host-wm_member=") && sc.includes("HttpOnly") && sc.includes("Secure"));
const cookie = sc.split(";")[0];
r = await worker.fetch(post("/members/api/verify", { email: "member@example.com", code }), env);
check("code single use", r.status === 400);
r = await worker.fetch(req("/members/api/notes", { headers: { cookie } }), env); d = await r.json();
check("member feed full", d.member === true && d.notes[0].body === "secret body");
r = await worker.fetch(req("/notes/", { headers: { cookie } }), env); h = await r.text();
check("member notes page shows signed in bar", h.includes("Signed in as member@example.com") && !h.includes("Full notes are for members"));
const tampered = cookie.slice(0, -3) + "abc";
r = await worker.fetch(req("/members/api/notes", { headers: { cookie: tampered } }), env); d = await r.json();
check("tampered cookie rejected", d.member === false);
r = await worker.fetch(req("/members/?next=/notes/"), env); h = await r.text();
check("sign-in page renders", h.includes("Member sign in · Wiseman Capital") && h.includes("Email me a code") && h.includes("Preview only"));
r = await worker.fetch(req("/members/", { headers: { cookie } }), env); h = await r.text();
check("signed-in page", h.includes("You're signed in") && h.includes("/members/sign-out/"));
r = await worker.fetch(req("/members/?next=//evil.com"), env); h = await r.text();
check("open redirect blocked", h.includes('var next="/notes/"'));
r = await worker.fetch(req("/members/sign-out/"), env);
check("sign out clears", r.status === 302 && (r.headers.get("set-cookie") || "").includes("Max-Age=0"));
// production host ignores test mode; with no Stripe key a stranger gets the generic answer and no code
r = await worker.fetch(new Request("https://www.wisemancap.com/members/api/send-code", { method: "POST", body: JSON.stringify({ email: "member@example.com" }) }), env); d = await r.json();
check("test mode off on prod host", r.status === 200 && d.ok && !d.preview_code);
// rate limit
for (let i = 0; i < 6; i++) r = await worker.fetch(post("/members/api/send-code", { email: "rl@example.com" }), env);
check("rate limit per email", r.status === 429);
// no bindings: site still passes through
r = await worker.fetch(req("/notes/"), {}); h = await r.text();
check("no bindings: notes page still serves", r.status === 200 && h.includes("Full notes are for members"));
r = await worker.fetch(req("/members/api/notes"), {}); d = await r.json();
check("no bindings: visitor feed", d.member === false);
r = await worker.fetch(req("/members/api/notes"), { ...env, NOTES_FEED_KEY: "k123" }); await r.json();
check("feed key sent when set", lastFeedKey === "k123");
r = await worker.fetch(req("/members/api/notes"), env); await r.json();
check("no feed key when unset", lastFeedKey === null);
console.log(ok ? "ALL PASS" : "SOME FAILED");
