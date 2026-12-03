// Wiseman Capital site worker v39 (Nov 30 2026): member sign-in.
//
// Adds an email one-time-code sign-in. Only emails with an active paid Stripe
// subscription (or on the MEMBERS_KV allowlist) get in. Everything else is served
// exactly as v38 serves it: every request is passed through to the v38
// deployment (UPSTREAM), which passes on to v37 and the site assets.
//
// What is locked: the feeds listed in GATED_FEEDS. Pages themselves stay public,
// so visitors still see what members get; on a locked page visitors see the
// ticker and type of each item, and members see everything.
//   /notes/  Analyst Notes: the page's feed is swapped for /members/api/notes,
//            which gives visitors ticker, type and time only.
//
// Routes added:
//   GET  /members/                  sign-in page (or "you're signed in")
//   POST /members/api/send-code     {email} -> emails a 6-digit code (10 min)
//   POST /members/api/verify        {email, code} -> sets the session cookie
//   GET  /members/sign-out/         clears the cookie
//   GET  /members/api/notes         members: full feed; visitors: teaser feed
//
// Session: signed cookie __Host-wm_member (HMAC-SHA256 with SESSION_SECRET),
// 30 days, re-checked against Stripe every 12 hours, so a cancelled member
// loses access within 12 hours of the subscription ending.
//
// Bindings (Pages project settings, never in code):
//   MEMBERS_KV      KV namespace wiseman-members (codes, rate limits, allowlist)
//   SESSION_SECRET  secret, random
//   STRIPE_KEY      secret, restricted key: Customers read + Subscriptions read
//   RESEND_KEY      secret, Resend API key (sends the codes)
//   NOTES_FEED_KEY  optional secret sent as x-feed-key to the notes API once it is locked
//   MAIL_FROM       e.g. "Wiseman Capital <members@send.wisemancap.com>"
//   TEST_MODE, TEST_MEMBERS  preview only: no email or Stripe call, the code is
//                   shown on screen. Ignored on www.wisemancap.com.
//
// Rollback: roll the Pages project back to the v38 deployment (9bb3283f).

const UPSTREAM = "https://9bb3283f.wiseman-site-6rc.pages.dev"; // v38, live Nov 29 2026
const NOTES_FEED = "https://wiseman-si-api.pages.dev/api/notes";
const JOIN = "https://join.wisemancap.com";
const PROD_HOSTS = new Set(["www.wisemancap.com", "wisemancap.com"]);
const COOKIE = "__Host-wm_member";
const SESSION_DAYS = 30;
const RECHECK_MS = 12 * 3600 * 1000;
const CODE_TTL = 600;
const ACTIVE = new Set(["active", "trialing", "past_due"]);
const DROP = /^(host|cf-|x-forwarded-|x-real-ip|cdn-loop)/i;
const enc = new TextEncoder();

// ---------- plumbing ----------

function upstreamHeaders(request) {
  const h = new Headers();
  for (const [k, v] of request.headers) if (!DROP.test(k)) h.set(k, v);
  return h;
}

async function pass(request, url) {
  const hasBody = !["GET", "HEAD"].includes(request.method);
  const r = await fetch(UPSTREAM + url.pathname + url.search, {
    method: request.method, headers: upstreamHeaders(request),
    body: hasBody ? request.body : undefined, redirect: "manual"
  });
  const out = new Response(r.body, r);
  const loc = out.headers.get("location");
  if (loc && loc.startsWith(UPSTREAM)) out.headers.set("location", loc.slice(UPSTREAM.length) || "/");
  return out;
}

function json(obj, status, extra) {
  const h = new Headers({ "content-type": "application/json", "cache-control": "no-store" });
  if (extra) for (const [k, v] of Object.entries(extra)) h.append(k, v);
  return new Response(JSON.stringify(obj), { status: status || 200, headers: h });
}

function esc(s) {
  return String(s == null ? "" : s).replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

function b64u(bytes) {
  let s = "";
  for (const b of new Uint8Array(bytes)) s += String.fromCharCode(b);
  return btoa(s).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}
function unb64u(s) {
  s = s.replace(/-/g, "+").replace(/_/g, "/");
  while (s.length % 4) s += "=";
  return atob(s);
}

async function hmac(secret, data) {
  const key = await crypto.subtle.importKey("raw", enc.encode(secret), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  return b64u(await crypto.subtle.sign("HMAC", key, enc.encode(data)));
}
async function sha(s) { return b64u(await crypto.subtle.digest("SHA-256", enc.encode(s))); }

function safeEq(a, b) {
  if (typeof a !== "string" || typeof b !== "string" || a.length !== b.length) return false;
  let d = 0;
  for (let i = 0; i < a.length; i++) d |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return d === 0;
}

function normEmail(e) {
  e = String(e || "").trim().toLowerCase();
  return e.length <= 254 && /^[^\s@<>()",;:]+@[^\s@<>()",;:]+\.[a-z]{2,}$/.test(e) ? e : null;
}

function testMode(env, url) {
  return env.TEST_MODE === "1" && !PROD_HOSTS.has(url.hostname);
}

function ready(env) {
  return !!(env.MEMBERS_KV && env.SESSION_SECRET && env.SESSION_SECRET.length >= 32);
}

// ---------- membership check ----------

async function stripeGet(env, path) {
  const r = await fetch("https://api.stripe.com/v1/" + path, {
    headers: { authorization: "Bearer " + env.STRIPE_KEY, "stripe-version": "2024-06-20" }
  });
  if (!r.ok) throw new Error("stripe " + r.status);
  return r.json();
}

// true: active paid member; false: not a member; throws if Stripe can't be reached.
async function isMember(env, url, email) {
  if (await env.MEMBERS_KV.get("allow:" + email)) return true;
  if (testMode(env, url)) {
    return String(env.TEST_MEMBERS || "").toLowerCase().split(",").map(s => s.trim()).includes(email);
  }
  if (!env.STRIPE_KEY) return false; // no key yet: only the allow list gets in
  const ids = new Set();
  const list = await stripeGet(env, "customers?limit=20&email=" + encodeURIComponent(email));
  for (const c of list.data || []) ids.add(c.id);
  if (!ids.size) {
    // Stripe's email filter is case-sensitive; search is not.
    try {
      const s = await stripeGet(env, "customers/search?limit=20&query=" + encodeURIComponent("email:'" + email.replace(/'/g, "") + "'"));
      for (const c of s.data || []) ids.add(c.id);
    } catch (e) { /* search unavailable: fall through */ }
  }
  for (const id of ids) {
    const subs = await stripeGet(env, "subscriptions?limit=20&status=all&customer=" + encodeURIComponent(id));
    if ((subs.data || []).some(s => ACTIVE.has(s.status))) return true;
  }
  return false;
}

// ---------- session cookie ----------

async function makeCookie(env, email) {
  const now = Date.now();
  const body = b64u(enc.encode(JSON.stringify({ e: email, x: now + SESSION_DAYS * 86400000, c: now })));
  const sig = await hmac(env.SESSION_SECRET, body);
  return COOKIE + "=" + body + "." + sig + "; Path=/; Max-Age=" + SESSION_DAYS * 86400 + "; HttpOnly; Secure; SameSite=Lax";
}
const CLEAR = COOKIE + "=; Path=/; Max-Age=0; HttpOnly; Secure; SameSite=Lax";

function readCookie(request) {
  const m = (request.headers.get("cookie") || "").match(new RegExp("(?:^|;\\s*)" + COOKIE.replace(/[-]/g, "\\-") + "=([^;]+)"));
  return m ? m[1] : null;
}

// Returns { email, setCookie } for a member, or { email: null, setCookie } otherwise.
async function session(request, env, url) {
  const raw = readCookie(request);
  if (!raw || !ready(env)) return { email: null };
  const [body, sig] = raw.split(".");
  if (!body || !sig || !safeEq(sig, await hmac(env.SESSION_SECRET, body))) return { email: null, setCookie: CLEAR };
  let d;
  try { d = JSON.parse(unb64u(body)); } catch (e) { return { email: null, setCookie: CLEAR }; }
  if (!d || typeof d.e !== "string" || !(d.x > Date.now())) return { email: null, setCookie: CLEAR };
  if (Date.now() - d.c < RECHECK_MS) return { email: d.e };
  try {
    if (await isMember(env, url, d.e)) return { email: d.e, setCookie: await makeCookie(env, d.e) };
    return { email: null, setCookie: CLEAR };
  } catch (e) {
    return { email: d.e }; // Stripe unreachable: keep the member in, check next time.
  }
}

// ---------- rate limits (KV, best effort) ----------

async function bump(env, key, limit, ttl) {
  const n = parseInt(await env.MEMBERS_KV.get(key) || "0", 10);
  if (n >= limit) return false;
  await env.MEMBERS_KV.put(key, String(n + 1), { expirationTtl: ttl });
  return true;
}

// ---------- email ----------

function codeEmail(code) {
  const text = "Your Wiseman Capital sign-in code is " + code + ".\n\nIt works once and expires in 10 minutes. " +
    "If you didn't ask for it, you can ignore this email.\n\nWiseman Capital · wisemancap.com";
  const html = '<div style="font-family:Inter,Segoe UI,Helvetica,Arial,sans-serif;max-width:480px;margin:0 auto;padding:32px 24px;color:#1f2937">' +
    '<div style="font:600 15px/1 Georgia,serif;letter-spacing:.17em;color:#0b2545">WISEMAN CAPITAL</div>' +
    '<div style="height:2px;width:44px;background:#0b2545;margin:18px 0 26px"></div>' +
    '<p style="margin:0 0 18px;font-size:16px">Your sign-in code:</p>' +
    '<p style="margin:0 0 24px;font:600 34px/1 Inter,Segoe UI,Helvetica,Arial,sans-serif;letter-spacing:.18em;color:#0b2545">' + code + '</p>' +
    '<p style="margin:0 0 8px;font-size:14px;color:#4b5563">It works once and expires in 10 minutes.</p>' +
    '<p style="margin:0;font-size:14px;color:#4b5563">If you didn\'t ask for it, you can ignore this email.</p>' +
    '</div>';
  return { subject: "Your Wiseman Capital sign-in code: " + code, text, html };
}

async function sendCode(env, email, code) {
  const m = codeEmail(code);
  const r = await fetch("https://api.resend.com/emails", {
    method: "POST",
    headers: { authorization: "Bearer " + env.RESEND_KEY, "content-type": "application/json" },
    body: JSON.stringify({ from: env.MAIL_FROM, to: [email], subject: m.subject, text: m.text, html: m.html })
  });
  if (!r.ok) throw new Error("mail " + r.status);
}

// ---------- API ----------

const GENERIC = "If that email has an active membership, a 6-digit code is on its way. It expires in 10 minutes.";

async function apiSendCode(request, env, url) {
  if (!ready(env)) return json({ ok: false, message: "Sign-in isn't available right now. Please try again later." }, 503);
  let body = {};
  try { body = await request.json(); } catch (e) {}
  const email = normEmail(body.email);
  if (!email) return json({ ok: false, message: "Please enter a valid email address." }, 400);
  const ip = request.headers.get("cf-connecting-ip") || "0";
  const eh = await sha("e:" + email);
  if (!await bump(env, "rl:ip:" + await sha(ip), 20, 3600) ||
      !await bump(env, "rl:em:" + eh, 5, 3600)) {
    return json({ ok: false, message: "Too many tries. Please wait a bit and try again." }, 429);
  }
  let member;
  try { member = await isMember(env, url, email); }
  catch (e) { return json({ ok: false, message: "We couldn't check memberships just now. Please try again in a minute." }, 503); }
  const out = { ok: true, message: GENERIC };
  if (member) {
    const buf = new Uint32Array(1);
    crypto.getRandomValues(buf);
    const code = String(buf[0] % 1000000).padStart(6, "0");
    await env.MEMBERS_KV.put("code:" + eh, JSON.stringify({ h: await hmac(env.SESSION_SECRET, email + ":" + code), t: 0 }), { expirationTtl: CODE_TTL });
    if (testMode(env, url)) out.preview_code = code;
    else {
      try { await sendCode(env, email, code); }
      catch (e) { return json({ ok: false, message: "We couldn't send the email just now. Please try again in a minute." }, 503); }
    }
  }
  return json(out);
}

async function apiVerify(request, env, url) {
  if (!ready(env)) return json({ ok: false, message: "Sign-in isn't available right now." }, 503);
  let body = {};
  try { body = await request.json(); } catch (e) {}
  const email = normEmail(body.email);
  const code = String(body.code || "").replace(/\D/g, "");
  if (!email || code.length !== 6) return json({ ok: false, message: "Enter the 6-digit code from the email." }, 400);
  const key = "code:" + await sha("e:" + email);
  const rec = await env.MEMBERS_KV.get(key, "json");
  if (!rec) return json({ ok: false, message: "That code has expired. Ask for a new one." }, 400);
  if (!safeEq(rec.h, await hmac(env.SESSION_SECRET, email + ":" + code))) {
    if (rec.t + 1 >= 5) await env.MEMBERS_KV.delete(key);
    else await env.MEMBERS_KV.put(key, JSON.stringify({ h: rec.h, t: rec.t + 1 }), { expirationTtl: CODE_TTL });
    return json({ ok: false, message: rec.t + 1 >= 5 ? "Too many wrong codes. Ask for a new one." : "That code isn't right. Check the email and try again." }, 400);
  }
  await env.MEMBERS_KV.delete(key);
  return json({ ok: true }, 200, { "set-cookie": await makeCookie(env, email) });
}

// Analyst Notes feed: members get it all; visitors get ticker, type and time.
async function apiNotes(request, env, url, s) {
  const limit = Math.min(parseInt(url.searchParams.get("limit") || "200", 10) || 200, 500);
  let d;
  try {
    const fh = env.NOTES_FEED_KEY ? { "x-feed-key": env.NOTES_FEED_KEY } : {};
    const r = await fetch(NOTES_FEED + "?limit=" + limit, { headers: fh, cf: { cacheTtl: 30, cacheEverything: true } });
    if (!r.ok) throw new Error("notes " + r.status);
    d = await r.json();
  } catch (e) { return json({ error: "notes unavailable" }, 502); }
  const notes = Array.isArray(d.notes) ? d.notes : [];
  const out = s.email ? { notes, member: true } : {
    member: false,
    notes: notes.map(n => ({
      ticker: n.ticker, action: n.action, published_at: n.published_at, received_at: n.received_at,
      headline: "Members only. Sign in to read the firm, rating, price target and the analyst's case.",
      locked: true
    }))
  };
  const h = { "vary": "cookie" };
  if (s.setCookie) h["set-cookie"] = s.setCookie;
  return json(out, 200, h);
}

// ---------- pages ----------

const AUTH_CSS = `<style id="wm-v39">
.wm-signin{display:inline-flex;align-items:center;height:42px;padding:0 4px;font:500 14px/1 var(--wm-sans);color:var(--wm-muted)!important;text-decoration:none!important;white-space:nowrap}
.wm-signin:hover{color:var(--wm-ink)!important}
.wm-nav+.wm-signin{margin-left:6px}
@media (max-width:960px){.wm-header .wm-signin{display:none}}
.wm-gate{max-width:1240px;margin:0 auto;padding:28px max(24px,env(safe-area-inset-left,0px)) 0;box-sizing:border-box}
.wm-gate-box{background:var(--wm-navy);color:#fff;border-radius:3px;padding:26px 30px;display:flex;gap:18px 28px;align-items:center;justify-content:space-between;flex-wrap:wrap}
.wm-gate-box h2{color:#fff!important;font-size:24px!important;margin:0 0 6px}
.wm-gate-box p{margin:0;color:#c5d2e3;font-size:15px;max-width:60ch}
.wm-gate-box .btn-row{margin:0}
.wm-gate-box .btn{background:#fff!important;color:var(--wm-navy)!important;border-color:#fff!important}
.wm-gate-box .btn.ghost{background:transparent!important;color:#fff!important;border-color:rgba(255,255,255,.45)!important}
.wm-member-bar{max-width:1240px;margin:0 auto;padding:18px max(24px,env(safe-area-inset-left,0px)) 0;box-sizing:border-box;font-size:14px;color:var(--wm-muted)}
.wm-member-bar a{color:var(--wm-navy);font-weight:600}
.note.locked h2{font-family:var(--wm-sans)!important;font-size:15px!important;color:var(--wm-muted)!important;font-weight:500!important}
.wm-auth{max-width:520px;margin:0 auto;padding:96px 24px 120px}
.wm-auth h1{font-size:clamp(36px,4.4vw,52px)!important;margin:0 0 14px}
.wm-auth .lede{font-size:17px!important;margin:0 0 30px}
.wm-auth label{display:block;font:600 11.5px/1 var(--wm-sans);letter-spacing:.2em;text-transform:uppercase;color:var(--wm-navy-3);margin:0 0 10px}
.wm-auth input{width:100%;box-sizing:border-box;height:52px;padding:0 16px;border:1px solid var(--wm-line-2);border-radius:2px;font:500 17px/1 var(--wm-sans);color:var(--wm-ink);background:#fff;outline:none}
.wm-auth input:focus{border-color:var(--wm-navy)}
.wm-auth input.code{letter-spacing:.4em;font-size:24px;text-align:center}
.wm-auth .btn{width:100%;margin-top:16px;cursor:pointer}
.wm-auth .msg{margin:16px 0 0;font-size:15px;color:var(--wm-muted);min-height:1.4em}
.wm-auth .msg.err{color:var(--wm-down)}
.wm-auth .alt{margin-top:34px;padding-top:24px;border-top:1px solid var(--wm-line);font-size:15px;color:var(--wm-muted)}
.wm-auth .alt a{color:var(--wm-navy);font-weight:600}
.wm-auth .link{background:none;border:0;padding:0;color:var(--wm-navy);font:600 14px/1 var(--wm-sans);cursor:pointer;margin-top:14px}
.wm-auth .preview{margin:18px 0 0;padding:12px 14px;border:1px dashed var(--wm-gold);font-size:14px;color:var(--wm-ink)}
.wm-auth [hidden]{display:none!important}
</style>`;

function hasMemberCookie(request) {
  return (request.headers.get("cookie") || "").split(/;\s*/).some(c => c.startsWith(COOKIE + "="));
}

function withHeaderLink(h, signedIn) {
  const label = signedIn ? "Member account" : "Member sign in";
  h = h.replace("</head>", AUTH_CSS + "</head>");
  h = h.replace(/(<\/nav>\s*)(<a class="wm-cta")/, '$1<a class="wm-signin" href="/members/">' + label + '</a>\n    $2');
  h = h.replace(/(<a class="wm-menu-cta")/, '<a href="/members/">' + label + '</a>\n      $1');
  return h;
}

function signInMain(s, next, test) {
  if (s.email) {
    return '<main><section class="wm-auth"><p class="kicker">Members</p><div class="signal-line" aria-hidden="true"></div>' +
      '<h1>You\'re signed in.</h1><p class="lede">Signed in as ' + esc(s.email) + '.</p>' +
      '<a class="btn" href="' + esc(next) + '">Continue</a>' +
      '<div class="alt"><a href="/members/sign-out/">Sign out</a></div></section></main>';
  }
  return '<main><section class="wm-auth" id="auth"><p class="kicker">Members</p><div class="signal-line" aria-hidden="true"></div>' +
    '<h1>Member sign in</h1>' +
    '<p class="lede">Enter the email you used to join. We\'ll send a 6-digit code. No password needed.</p>' +
    '<form id="f1" novalidate><label for="em">Email</label>' +
    '<input id="em" type="email" autocomplete="email" inputmode="email" required>' +
    '<button class="btn" type="submit">Email me a code</button></form>' +
    '<form id="f2" novalidate hidden><label for="cd">6-digit code</label>' +
    '<input id="cd" class="code" inputmode="numeric" autocomplete="one-time-code" maxlength="6" required>' +
    '<button class="btn" type="submit">Sign in</button>' +
    '<button class="link" type="button" id="back">Use a different email</button></form>' +
    '<p class="msg" id="msg" role="status"></p>' +
    (test ? '<p class="preview" id="pv" hidden></p>' : '') +
    '<div class="alt">Not a member yet? <a href="' + JOIN + '">Become a member</a></div>' +
    '</section></main>' +
    '<script>(function(){var next=' + JSON.stringify(next) + ';var f1=document.getElementById("f1"),f2=document.getElementById("f2"),em=document.getElementById("em"),cd=document.getElementById("cd"),msg=document.getElementById("msg"),pv=document.getElementById("pv");' +
    'function say(t,e){msg.textContent=t||"";msg.className="msg"+(e?" err":"");}' +
    'function post(u,b){return fetch(u,{method:"POST",headers:{"content-type":"application/json"},body:JSON.stringify(b),credentials:"same-origin"}).then(function(r){return r.json().catch(function(){return{ok:false,message:"Something went wrong. Please try again."};});});}' +
    'f1.addEventListener("submit",function(e){e.preventDefault();var b=f1.querySelector("button");b.disabled=true;say("Sending…");post("/members/api/send-code",{email:em.value}).then(function(d){b.disabled=false;if(!d.ok){say(d.message,true);return;}f1.hidden=true;f2.hidden=false;say(d.message);if(pv&&d.preview_code){pv.hidden=false;pv.textContent="Preview only, no email sent: the code is "+d.preview_code;}cd.focus();});});' +
    'f2.addEventListener("submit",function(e){e.preventDefault();var b=f2.querySelector("button");b.disabled=true;say("Checking…");post("/members/api/verify",{email:em.value,code:cd.value}).then(function(d){b.disabled=false;if(!d.ok){say(d.message,true);return;}say("Signed in.");location.href=next;});});' +
    'document.getElementById("back").addEventListener("click",function(){f2.hidden=true;f1.hidden=false;cd.value="";say("");if(pv)pv.hidden=true;em.focus();});})();</script>';
}

function safeNext(v) {
  return typeof v === "string" && /^\/(?!\/)[\w\-\/.#?=&%]*$/.test(v) && !v.startsWith("/members/") ? v : "/notes/";
}

async function signInPage(request, env, url, s) {
  const base = await fetch(UPSTREAM + "/disclaimer/", { headers: upstreamHeaders(request) });
  let h = await base.text();
  h = withHeaderLink(h, !!s.email);
  h = h.replace(/<title>[\s\S]*?<\/title>/, "<title>Member sign in · Wiseman Capital</title>");
  h = h.replace(/<meta name="robots"[^>]*>/g, "").replace("</head>", '<meta name="robots" content="noindex"></head>');
  h = h.replace(/<main[\s\S]*<\/main>/, () => signInMain(s, safeNext(url.searchParams.get("next")), testMode(env, url)));
  const headers = new Headers({ "content-type": "text/html; charset=utf-8", "cache-control": "private, no-store" });
  if (s.setCookie) headers.append("set-cookie", s.setCookie);
  return new Response(h, { status: 200, headers });
}

function notesPage(h, s) {
  h = h.replace('"https://wiseman-si-api.pages.dev/api/notes?limit=200"', '"/members/api/notes?limit=200"');
  // Mark teaser cards so they read as locked.
  h = h.replace("return '<article class=\"note\">' +", "return '<article class=\"note' + (n.locked ? ' locked' : '') + '\">' +");
  const bar = s.email
    ? '<div class="wm-member-bar">Signed in as ' + esc(s.email) + ' · <a href="/members/sign-out/">Sign out</a></div>'
    : '<div class="wm-gate"><div class="wm-gate-box"><div><h2>Full notes are for members.</h2>' +
      '<p>Visitors see which stocks the Street is moving on. Members see the firm, rating, price target and the analyst\'s case for every call.</p></div>' +
      '<div class="btn-row"><a class="btn" href="/members/?next=/notes/">Member sign in</a><a class="btn ghost" href="' + JOIN + '">Become a member</a></div></div></div>';
  return h.replace('<div class="notes-wrap">', bar + '\n      <div class="notes-wrap">');
}

// ---------- entry ----------

export default {
  async fetch(request, env) {
    env = env || {};
    const url = new URL(request.url);
    const p = url.pathname;

    if (p === "/members" ) return Response.redirect(url.origin + "/members/" + url.search, 301);
    if (p.startsWith("/members/")) {
      if (p === "/members/api/send-code" && request.method === "POST") return apiSendCode(request, env, url);
      if (p === "/members/api/verify" && request.method === "POST") return apiVerify(request, env, url);
      const s = await session(request, env, url);
      if (p === "/members/api/notes") return apiNotes(request, env, url, s);
      if (p === "/members/sign-out/" || p === "/members/sign-out") {
        return new Response(null, { status: 302, headers: { location: "/", "set-cookie": CLEAR, "cache-control": "no-store" } });
      }
      if (p === "/members/" || p === "/members/index.html") return signInPage(request, env, url, s);
      return new Response("Not found", { status: 404 });
    }

    const r = await pass(request, url);
    if (request.method !== "GET" || r.status !== 200 || !(r.headers.get("content-type") || "").includes("text/html")) return r;
    let h = await r.text();
    const headers = new Headers(r.headers);
    headers.delete("content-length");
    headers.delete("etag");
    headers.append("vary", "cookie");
    if (p === "/notes/" || p === "/notes/index.html") {
      const s = await session(request, env, url);
      h = notesPage(withHeaderLink(h, !!s.email), s);
      headers.set("cache-control", "private, no-store");
      if (s.setCookie) headers.append("set-cookie", s.setCookie);
    } else {
      h = withHeaderLink(h, hasMemberCookie(request));
    }
    return new Response(h, { status: 200, headers });
  }
};
