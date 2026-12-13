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
};
