// Cloudflare Worker: starts the "Collect TTC snapshots" workflow on time.
// Cron trigger: */5 * * * *
// Secret GITHUB_TOKEN: fine-grained token, Toronto-Pulse only, Actions: read and write.

const WORKFLOW =
  "https://api.github.com/repos/bipinapoudel/Toronto-Pulse/actions/workflows/collect.yml/dispatches";

export default {
  async scheduled(event, env) {
    const response = await fetch(WORKFLOW, {
      method: "POST",
      headers: {
        Authorization: `Bearer ${env.GITHUB_TOKEN}`,
        Accept: "application/vnd.github+json",
        "User-Agent": "toronto-pulse-timer",
      },
      body: JSON.stringify({ ref: "main", inputs: { from_timer: "true" } }),
    });
    // Throwing marks the run as failed in Cloudflare's logs.
    if (!response.ok) throw new Error(`GitHub returned HTTP ${response.status}`);
  },
};
