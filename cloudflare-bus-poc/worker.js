// muse-bus-poc — append-only message bus proof of concept.
// Secondary transport POC (2026-12-09): proves Worker + KV append/read.
// Auth: every request requires Authorization: Bearer <BUS_TOKEN> (secret binding).
// KV binding: BUS_KV (existing SHARE_KV namespace).
// Key scheme: buspoc:{channel}:head (counter), buspoc:{channel}:msg:{seq}.
// Append-only by design: no update or delete endpoints exist.

function json(obj, status = 200) {
  return new Response(JSON.stringify(obj), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

export default {
  async fetch(request, env) {
    const auth = request.headers.get("Authorization") || "";
    if (auth !== `Bearer ${env.BUS_TOKEN}`) {
      return json({ error: "unauthorized" }, 401);
    }

    const url = new URL(request.url);
    const m = url.pathname.match(/^\/channels\/([^/]+)\/messages$/);
    if (!m) {
      return json({ error: "not found" }, 404);
    }
    const channel = decodeURIComponent(m[1]);
    const headKey = `buspoc:${channel}:head`;

    if (request.method === "POST") {
      let payload;
      try {
        payload = await request.json();
      } catch {
        return json({ error: "invalid json" }, 400);
      }
      // POC-grade counter: read-modify-write, NOT race-proof under
      // concurrent writers. Named limitation, accepted for POC scope.
      const cur = parseInt((await env.BUS_KV.get(headKey)) || "0", 10);
      const seq = cur + 1;
      const record = {
        seq,
        ts: new Date().toISOString(),
        from: payload.from,
        kind: payload.kind,
        body: payload.body,
      };
      await env.BUS_KV.put(
        `buspoc:${channel}:msg:${seq}`,
        JSON.stringify(record)
      );
      await env.BUS_KV.put(headKey, String(seq));
      return json(record, 201);
    }

    if (request.method === "GET") {
      const since = parseInt(url.searchParams.get("since_seq") || "0", 10);
      const head = parseInt((await env.BUS_KV.get(headKey)) || "0", 10);
      const messages = [];
      for (let s = since + 1; s <= head; s++) {
        const raw = await env.BUS_KV.get(`buspoc:${channel}:msg:${s}`);
        if (raw) messages.push(JSON.parse(raw));
      }
      return json({ channel, head_seq: head, messages });
    }

    return json({ error: "method not allowed" }, 405);
  },
};
