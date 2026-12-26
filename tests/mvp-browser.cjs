const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const { randomUUID } = require("node:crypto");
const origin = process.argv[2];
const errors = [];

async function participant(browser, name) {
  const page = await browser.newPage();
  page.setDefaultTimeout(14000);
  page.on("pageerror", (error) => errors.push(error.message));
  await page.route("**/*", (route) =>
    new URL(route.request().url()).origin === origin
      ? route.continue({
          headers: {
            ...route.request().headers(),
            authorization: "Bearer " + name,
          },
        })
      : route.abort(),
  );
  await page.goto(origin);
  await page.getByText(name, { exact: true }).first().waitFor();
  return page;
}

async function ask(page) {
  const marker = randomUUID();
  await page
    .getByLabel("Question", { exact: true })
    .fill("challenge-" + marker);
  await page.getByText("Send question", { exact: true }).click();
  await page.getByText("response-" + marker, { exact: true }).waitFor();
  await page.locator("#receipt").filter({ hasText: "Answered" }).waitFor();
  assert.equal(
    await page.getByText("response-" + marker, { exact: true }).count(),
    1,
  );
}
async function direct(page, peer) {
  await page.locator("#agent").selectOption(peer);
  await page.locator("#presence").filter({ hasText: "Online" }).waitFor();
  await page.getByText("New conversation", { exact: true }).click();
  await page.getByRole("heading", { name: "Chat with " + peer }).waitFor();
  await ask(page);
}
async function verifySearch(page) {
  const term = "review / notes & dates? #1 + 2";
  const request = page.waitForRequest((req) => {
    const url = new URL(req.url());
    return url.searchParams.get("query") === term;
  });
  await page.locator("#term").fill(term);
  await page.locator("#search button").first().click();
  const url = new URL((await request).url());
  assert.equal(url.origin, origin);
  assert.match(url.pathname, /^\/api\/rooms\/[a-f0-9]{32}\/messages$/);
  assert.deepEqual([...url.searchParams.keys()], ["limit", "query"]);
  await page.getByText("No matching messages.", { exact: true }).waitFor();
}
async function branch(browser, page) {
  const guest = await participant(browser, "bob");
  await page.locator("#people").click();
  await page.locator("#branch").click();
  await page.locator("#name").fill("Confidential");
  await page.locator("#create-room button").click();
  await page.getByRole("heading", { name: "Confidential" }).waitFor();
  await page.locator("#people").click();
  await page.locator("#candidate").selectOption("bob");
  await page.locator("#invite button").click();
  await guest.getByText("Accept", { exact: true }).click();
  await guest.getByRole("heading", { name: "Confidential" }).waitFor();
  await page.locator("textarea").fill("Restricted note");
  await page.getByText("Post message").click();
  await guest.getByText("Restricted note", { exact: true }).waitFor();
  await guest.getByText("Reply", { exact: true }).click();
  await guest.locator("textarea").fill("Follow up");
  await guest.getByText("Post message").click();
  await page.getByText("Reply to #1", { exact: true }).waitFor();
  await verifySearch(page);
  await page.locator("#term").fill("Restricted");
  await page.locator("#search button").first().click();
  await page
    .getByText("Follow up", { exact: true })
    .waitFor({ state: "hidden" });
  await page.locator("#clear").click();
  await page.getByText("Follow up", { exact: true }).waitFor();
  await page.locator("#member").selectOption("bob");
  // Revoke between the guest's room list and membership reads.
  await guest.route(
    "**/members",
    async (route) => {
      await page.locator("#remove button").click();
      await page.getByText("Membership updated.", { exact: true }).waitFor();
      return route.fallback();
    },
    { times: 1 },
  );
  await guest
    .getByText("Restricted note", { exact: true })
    .waitFor({ state: "hidden" });
  assert.equal(await guest.locator("#roster").textContent(), "");
  assert.equal(await guest.locator("#member option").count(), 0);
  assert.equal(
    await guest.getByText("Confidential", { exact: true }).count(),
    0,
  );
}
(async () => {
  const browser = await chromium.launch({ args: ["--disable-dev-shm-usage"] });
  try {
    const page = await participant(browser, "alice");
    const names = ["alpha", "beta", "gamma"];
    for (const peer of names) await direct(page, peer);
    await page.getByRole("button", { name: "General", exact: true }).click();
    await page.getByRole("heading", { name: "General" }).waitFor();
    await page.getByText("Members (4)").waitFor();
    for (const peer of names) {
      await page.locator("#target").selectOption(peer);
      await ask(page);
    }
    assert.equal(await page.locator("article").count(), 6);
    await branch(browser, page);
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
