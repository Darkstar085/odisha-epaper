const ALLOWED_HOSTS = new Set(["epaper.pragativadi.com", "epaper.sanchar.live"]);
const encoder = new TextEncoder();

function tokenMatches(actual, expected) {
  if (!actual || !expected) return false;
  const a = encoder.encode(actual);
  const b = encoder.encode(expected);
  return a.byteLength === b.byteLength && crypto.subtle.timingSafeEqual(a, b);
}

export default {
  async scheduled(_event, env) {
    const url = `https://api.github.com/repos/${env.GITHUB_REPO}/actions/workflows/${env.WORKFLOW_FILE}/dispatches`;
    const res = await fetch(url, {
      method: "POST",
      headers: {
        Authorization: `Bearer ${env.GH_PAT}`,
        Accept: "application/vnd.github+json",
        "User-Agent": "odisha-epaper-cf-trigger",
        "X-GitHub-Api-Version": "2026-03-10",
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
    if (!env.RELAY_TOKEN || !tokenMatches(auth, `Bearer ${env.RELAY_TOKEN}`)) {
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

    if (parsed.protocol !== "https:" || !ALLOWED_HOSTS.has(parsed.hostname) || parsed.port || parsed.username || parsed.password) {
      return new Response("Host not allowed", { status: 403 });
    }

    const fwdHeaders = new Headers();
    for (const h of ["User-Agent", "Accept", "Accept-Language", "Referer", "Cache-Control", "Pragma"]) {
      const val = request.headers.get(h);
      if (val) fwdHeaders.set(h, val);
    }

    let currentUrl = parsed.toString();
    let upstream;
    try {
      for (let hop = 0; hop < 4; hop++) {
        upstream = await fetch(currentUrl, {
          method: "GET",
          headers: fwdHeaders,
          redirect: "manual",
          signal: AbortSignal.timeout(25000),
        });
        if (upstream.status >= 300 && upstream.status < 400) {
          const location = upstream.headers.get("Location");
          if (!location) break;
          const next = new URL(location, currentUrl);
          if (next.protocol !== "https:" || !ALLOWED_HOSTS.has(next.hostname) || next.port || next.username || next.password) {
            return new Response("Redirect host not allowed", { status: 403 });
          }
          currentUrl = next.toString();
          continue;
        }
        break;
      }
    } catch {
      return new Response("Upstream fetch failed", { status: 502 });
    }

    const respHeaders = new Headers();
    const ct = upstream.headers.get("Content-Type");
    if (ct) respHeaders.set("Content-Type", ct);
    respHeaders.set("X-Final-URL", currentUrl);

    return new Response(upstream.body, {
      status: upstream.status,
      headers: respHeaders,
    });
  },
};
