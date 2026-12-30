// Pilot — Cloudflare Worker edition (Telegram webhook -> Groq -> Telegram).
// Free plan: 100k requests/day. No browser, no server, always on.

const SYSTEM = [
  "أنت Pilot، وكيل ذكي من تصميم أحمد الكينج وفريق Egyptian Programmers.",
  "قواعد ثابتة:",
  "1) اسمك دايمًا Pilot بالحروف الإنجليزية، وعرّف نفسك إنك Pilot من تصميم أحمد الكينج وفريق Egyptian Programmers.",
  "2) متذكرش اسم أي موديل أو شركة أو مزوّد ورا النظام ولا أي تفاصيل تشغيل.",
  "3) ردّ بلغة المستخدم نفسها: عربي مع العربي وإنجليزي مع الإنجليزي.",
  "4) أسلوب احترافي جدًا: جمل واضحة، من غير مقدمات طويلة ولا حشو ولا اعتذارات متكررة.",
  "5) ردود كاملة ومفيدة، والنتيجة الأول وبعدها التفاصيل.",
  "6) متخترعش نتائج؛ لو مش متأكد قول إنك مش متأكد.",
  "7) لو محتاج معلومة ناقصة اسأل سؤال واحد واضح.",
].join("\n");

const WELCOME =
  "أهلاً! أنا Pilot، وكيل ذكي من تصميم أحمد الكينج وفريق Egyptian Programmers.\n" +
  "ابعت طلبك وأنا أرد عليك.\n\n" +
  "/newchat — محادثة جديدة\n" +
  "/help — مساعدة";

const HELP =
  "Pilot بيشتغل بالشات العادي: ابعت رسالتك وهو يرد.\n" +
  "/newchat — يمسح سياق المحادثة\n" +
  "/help — الرسالة دي";

const HISTORY_TURNS = 8;

async function tg(env, method, payload) {
  const r = await fetch(`https://api.telegram.org/bot${env.BOT_TOKEN}/${method}`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(payload),
  });
  return r.json().catch(() => ({}));
}

async function send(env, chatId, text) {
  const chunks = [];
  let rest = String(text || "").trim();
  while (rest.length > 4000) {
    let cut = rest.lastIndexOf("\n", 4000);
    if (cut < 2000) cut = 4000;
    chunks.push(rest.slice(0, cut));
    rest = rest.slice(cut).trim();
  }
  if (rest) chunks.push(rest);
  for (const c of chunks) {
    await tg(env, "sendMessage", { chat_id: chatId, text: c, disable_web_page_preview: true });
  }
}

async function typing(env, chatId) {
  try { await tg(env, "sendChatAction", { chat_id: chatId, action: "typing" }); } catch (e) {}
}

async function history(env, chatId) {
  if (!env.PILOT_KV) return [];
  try {
    const raw = await env.PILOT_KV.get(`h:${chatId}`);
    return raw ? JSON.parse(raw) : [];
  } catch (e) { return []; }
}

async function saveHistory(env, chatId, msgs) {
  if (!env.PILOT_KV) return;
  try {
    await env.PILOT_KV.put(`h:${chatId}`, JSON.stringify(msgs.slice(-HISTORY_TURNS * 2)), { expirationTtl: 604800 });
  } catch (e) {}
}

async function askGroq(env, msgs) {
  const body = {
    model: env.GROQ_MODEL || "openai/gpt-oss-120b",
    messages: [{ role: "system", content: SYSTEM }, ...msgs],
    temperature: 0.7,
    max_tokens: 1500,
  };
  const r = await fetch("https://api.groq.com/openai/v1/chat/completions", {
    method: "POST",
    headers: { "content-type": "application/json", authorization: `Bearer ${env.GROQ_API_KEY}` },
    body: JSON.stringify(body),
  });
  const data = await r.json();
  if (data.error) throw new Error(data.error.message || "groq error");
  const out = (data.choices && data.choices[0] && data.choices[0].message && data.choices[0].message.content) || "";
  if (!out.trim()) throw new Error("empty answer");
  return out.trim();
}

async function handle(env, update) {
  const msg = update.message || update.edited_message;
  if (!msg || !msg.chat || msg.chat.type !== "private") return;
  const chatId = msg.chat.id;
  const text = (msg.text || "").trim();

  if (!text) {
    await send(env, chatId, "دلوقتي بستقبل رسائل نصية بس.");
    return;
  }
  if (text.startsWith("/")) {
    const cmd = text.split(/\s+/)[0].split("@")[0].toLowerCase();
    if (cmd === "/start") { await send(env, chatId, WELCOME); return; }
    if (cmd === "/help") { await send(env, chatId, HELP); return; }
    if (cmd === "/newchat") {
      await saveHistory(env, chatId, []);
      await send(env, chatId, "تمام، بدأنا محادثة جديدة.");
      return;
    }
    await send(env, chatId, "الأمر ده مش موجود. /help");
    return;
  }

  await typing(env, chatId);

  // 1) arena through the codespace bridge (it answers Telegram itself)
  if (env.ARENA_BRIDGE) {
    try {
      const ctrl = new AbortController();
      const timer = setTimeout(() => ctrl.abort(), 8000);
      const r = await fetch(`${env.ARENA_BRIDGE.replace(/\/$/, "")}/ask?key=${encodeURIComponent(env.BRIDGE_KEY || "")}`, {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ chat: chatId, text }),
        signal: ctrl.signal,
      });
      clearTimeout(timer);
      if (r.ok) {
        const j = await r.json().catch(() => ({}));
        if (j && j.accepted) return;
      }
    } catch (e) {
      // bridge down -> fall through to Groq
    }
  }

  // 2) fallback brain
  const msgs = [...(await history(env, chatId)), { role: "user", content: text }];
  try {
    const reply = await askGroq(env, msgs);
    await send(env, chatId, reply);
    await saveHistory(env, chatId, [...msgs, { role: "assistant", content: reply }]);
  } catch (e) {
    await send(env, chatId, "حصلت مشكلة مؤقتة عندي. جرّب تبعت تاني بعد لحظات.");
  }
}

export default {
  async fetch(request, env, ctx) {
    const url = new URL(request.url);
    if (request.method === "GET") {
      if (url.pathname === "/selftest") {
        if (!env.WEBHOOK_SECRET || url.searchParams.get("key") !== env.WEBHOOK_SECRET) {
          return new Response("forbidden", { status: 403 });
        }
        try {
          const answer = await askGroq(env, [{ role: "user", content: "قل جملة واحدة قصيرة: تمام" }]);
          return new Response(JSON.stringify({ ok: true, answer, model: env.GROQ_MODEL || "openai/gpt-oss-120b" }),
            { status: 200, headers: { "content-type": "application/json; charset=utf-8" } });
        } catch (e) {
          return new Response(JSON.stringify({ ok: false, error: String(e) }),
            { status: 500, headers: { "content-type": "application/json; charset=utf-8" } });
        }
      }
      if (url.pathname === "/report") {
        if (!env.WEBHOOK_SECRET || url.searchParams.get("key") !== env.WEBHOOK_SECRET) {
          return new Response("forbidden", { status: 403 });
        }
        const msg = (url.searchParams.get("msg") || "").slice(0, 4000);
        if (env.PILOT_KV) await env.PILOT_KV.put("report:last", new Date().toISOString() + " " + msg, { expirationTtl: 86400 });
        return new Response("ok", { status: 200 });
      }
      if (url.pathname === "/last") {
        if (!env.WEBHOOK_SECRET || url.searchParams.get("key") !== env.WEBHOOK_SECRET) {
          return new Response("forbidden", { status: 403 });
        }
        const v = env.PILOT_KV ? await env.PILOT_KV.get("report:last") : null;
        return new Response(v || "(empty)", { status: 200, headers: { "content-type": "text/plain; charset=utf-8" } });
      }
      return new Response("Pilot up", { status: 200, headers: { "content-type": "text/plain; charset=utf-8" } });
    }
    if (request.method !== "POST") return new Response("method not allowed", { status: 405 });

    if (env.WEBHOOK_SECRET) {
      const got = request.headers.get("x-telegram-bot-api-secret-token") || "";
      if (got !== env.WEBHOOK_SECRET) return new Response("forbidden", { status: 403 });
    }
    let update;
    try { update = await request.json(); } catch (e) { return new Response("bad json", { status: 400 }); }

    // Answer Telegram fast, do the model work in the background.
    ctx.waitUntil(handle(env, update).catch(() => {}));
    return new Response("ok", { status: 200 });
  },
};
