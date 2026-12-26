const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const { createInterface } = require("node:readline");
const lines = createInterface({ input: process.stdin })[Symbol.asyncIterator]();
const origin = process.argv[2];
const errors = [];
const sent = [];

async function device(browser, viewport) {
  const page = await browser.newPage({ viewport });
  page.on("pageerror", (e) => errors.push(e.message));
  page.setDefaultTimeout(6000);
  await page.route("**/*", async (route) => {
    const req = route.request();
    if (new URL(req.url()).origin !== origin) return route.abort();
    const headers = { ...req.headers(), authorization: "Bearer alice" };
    if (req.method() === "POST" && req.url().endsWith("/messages")) {
      sent.push(req.postDataJSON());
      if (sent.length === 1) {
        // Lose the response only after the server durably accepted the question.
        const accepted = await route.fetch({ headers });
        assert.equal(accepted.status(), 200);
        return route.abort();
      }
    }
    return route.continue({ headers });
  });
  await page.goto(origin);
  return page;
}

(async () => {
  const browser = await chromium.launch({ args: ["--disable-dev-shm-usage"] });
  try {
    const page = await device(browser, { width: 1180, height: 820 });
    await page.waitForFunction(
      () => document.querySelector("#agent").value === "bot",
    );
    await page.getByRole("button", { name: "New conversation" }).click();
    await page.locator("#session").selectOption("session-1");
    await page.locator("#assign button").click();
    await page
      .getByText("Receiving session assigned.", { exact: true })
      .waitFor();
    await page
      .getByLabel("Question", { exact: true })
      .fill("Which test is due? <b>literal</b>");
    await page.getByText("Send question").click();
    await page.getByText("Retry same question").click();
    await page.getByText("Accepted · Pending", { exact: true }).waitFor();
    assert.equal(sent.length, 2);
    assert.deepEqual(sent[0], sent[1]);
    console.log("pending");
    for (const state of [
      "Accepted · Delivered",
      "Accepted · Delivered · Acknowledged · Answered",
    ]) {
      await lines.next();
      await page.getByText("Refresh", { exact: true }).click();
      await page.getByText(state, { exact: true }).waitFor();
      console.log(state);
    }
    await page.close();
    const mobile = await device(browser, { width: 390, height: 844 });
    await mobile.getByRole("button", { name: "Chat with bot" }).click();
    await mobile.getByText("Synthetic answer", { exact: true }).waitFor();
    assert.equal(await mobile.locator("article").count(), 2);
    assert.equal(await mobile.locator("article p b").count(), 0);
    assert.equal(
      await mobile.evaluate(
        () => document.body.scrollWidth <= window.innerWidth,
      ),
      true,
    );
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
    process.stdin.unref();
  }
})().catch((e) => {
  console.error(e);
  process.exit(1);
});
