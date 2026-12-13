const ALLOWED_HOSTS = new Set(["epaper.pragativadi.com", "epaper.sanchar.live"]);

export default {
  async scheduled(_event, env) {
    const url = `https://api.github.com/repos/${env.GITHUB_REPO}/actions/workflows/${env.WORKFLOW_FILE}/dispatches`;
    const res = await fetch(url, {
      method: "POST",
      headers: {
        Authorization: `Bearer ${env.GH_PAT}`,
        Accept: "application/vnd.github+json",
        "User-Agent": "odisha-epaper-cf-trigger",
        "X-GitHub-Api-Version": "2022-11-28",
      },
      body: JSON.stringify({ ref: env.GITHUB_REF || "main" }),
    });

    if (!res.ok) {
      const body = await res.text();
      throw new Error(`GitHub dispatch failed (${res.status}): ${body}`);
    }
  },

  async fetch(request, env) {
    const auth = request.headers.get("Authorization");
    if (!env.RELAY_TOKEN || auth !== `Bearer ${env.RELAY_TOKEN}`) {
      return new Response("Unauthorized", { status: 401 });
    }

    const reqUrl = new URL(request.url);
    const target = reqUrl.searchParams.get("url");
    if (!target) {
      return new Response("Missing url parameter", { status: 400 });
    }

    let parsed;
    try {
      parsed = new URL(target);
    } catch {
      return new Response("Invalid url", { status: 400 });
    }

    if (parsed.protocol !== "https:" || !ALLOWED_HOSTS.has(parsed.hostname)) {
      return new Response("Host not allowed", { status: 403 });
    }

    const fwdHeaders = new Headers();
    for (const h of ["User-Agent", "Accept", "Accept-Language", "Referer", "Cache-Control", "Pragma"]) {
      const val = request.headers.get(h);
      if (val) fwdHeaders.set(h, val);
    }

    const upstream = await fetch(parsed.toString(), {
      method: "GET",
      headers: fwdHeaders,
      redirect: "follow",
    });

    const respHeaders = new Headers();
    const ct = upstream.headers.get("Content-Type");
    if (ct) respHeaders.set("Content-Type", ct);
    respHeaders.set("X-Final-URL", upstream.url);

    return new Response(upstream.body, {
      status: upstream.status,
      headers: respHeaders,
    });
  },
};
