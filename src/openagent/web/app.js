"use strict";
const $ = (id) => document.getElementById(id);
const input = document.querySelector("textarea");
let directory = [],
  room,
  recipient,
  pending,
  receiptKey;
let busy = false;

async function api(path, data) {
  const res = await fetch("/api/" + path, {
    headers: {
      "X-API-Major": "1",
      "X-Authorization-Profile": "bound-v1",
      "Content-Type": "application/json",
    },
    method: data ? "POST" : "GET",
    body: data ? JSON.stringify(data) : undefined,
  });
  if (!res.ok) {
    const code = (await res.json()).error;
    if (code === "sign_in")
      throw new Error("Sign in through your organization's approved client.");
    if (code === "reconcile")
      throw new Error(
        "Retry window closed. Check the original receipt before sending again.",
      );
    if ([401, 404, 422].includes(res.status) && pending) {
      pending = undefined;
      input.readOnly = false;
      $("send").textContent = "Send question";
    }
    if (res.status === 404) {
      $("messages").replaceChildren();
      $("compose").hidden = $("assign").hidden = true;
    }
    throw new Error(
      "This operation is unavailable. Refresh to check your access.",
    );
  }
  return res.json();
}

async function run(fn) {
  if (busy) return;
  busy = true;
  const main = document.querySelector("main");
  main.inert = true;
  main.setAttribute("aria-busy", "true");
  $("notice").textContent = "";
  try {
    await fn();
  } catch (e) {
    $("notice").textContent = e.message;
  } finally {
    main.inert = false;
    main.removeAttribute("aria-busy");
    busy = false;
  }
}

async function list() {
  directory = await api("tower/discover");
  const rooms = await api("rooms");
  const prior = $("agent").value;
  $("agent").replaceChildren(
    ...directory.map((a) => new Option(a.name, a.name)),
  );
  if (directory.some((a) => a.name === prior)) $("agent").value = prior;
  $("new").disabled = !directory.length;
  $("rooms").replaceChildren();
  for (const r of rooms.filter((r) => r.state === "joined")) {
    const btn = document.createElement("button");
    btn.textContent = r.title;
    btn.setAttribute("aria-current", String(r.id === room));
    btn.onclick = () => run(() => openRoom(r));
    $("rooms").append(btn);
  }
}

async function read() {
  if (!room) return;
  const messages = $("messages");
  const page = await api("rooms/" + room + "/messages?limit=50");
  messages.replaceChildren();
  function append(batch) {
    for (const item of batch.items) {
      const article = document.createElement("article");
      const who = document.createElement("b"),
        body = document.createElement("p");
      if (item.kind === "question") article.className = "mine";
      who.textContent = item.author;
      body.textContent = item.body;
      article.append(who, body);
      messages.append(article);
    }
  }
  append(page);
  let cursor = page;
  while (cursor.items.length === 50) {
    cursor = await api(
      "rooms/" + room + "/messages?limit=50&after=" + cursor.next,
    );
    append(cursor);
  }
  if (cursor.next) await api("rooms/" + room + "/confirm/" + cursor.next, {});
  messages.scrollTop = messages.scrollHeight;
  if (!receiptKey) return;
  const r = await api("rooms/" + room + "/receipt/" + receiptKey);
  const labels = ["Accepted"];
  if (r.delivered !== null) labels.push("Delivered");
  if (r.acknowledged !== null) labels.push("Acknowledged");
  if (r.answer) labels.push("Answered");
  else if (r.expired) labels.push("Expired");
  else if (r.delivered === null) labels.push("Pending");
  $("receipt").textContent = labels.join(" · ");
}

function choices() {
  const sessions = directory.find((a) => a.name === recipient)?.sessions || [];
  $("assign").hidden = sessions.length < 2;
  $("session").replaceChildren(
    ...sessions.map(
      (s) => new Option(s.runtime + " · " + s.session_id, s.session_id),
    ),
  );
}

async function openRoom(r) {
  if (pending)
    throw new Error("Resolve the pending send before switching conversations.");
  room = r.id;
  recipient = r.peer;
  receiptKey = undefined;
  input.value = "";
  $("title").textContent = r.title;
  $("messages").replaceChildren();
  $("receipt").textContent = "Communication only";
  $("compose").hidden = true;
  await list();
  choices();
  await read();
  $("compose").hidden = r.closed || !recipient;
}

$("start").onsubmit = (e) => {
  e.preventDefault();
  return run(async () => {
    if (pending) throw new Error("Resolve the pending send first.");
    const peer = $("agent").value;
    const title = "Chat with " + peer;
    const { room: id } = await api("rooms", { title, kind: "direct", peer });
    await openRoom({ id, title, peer });
  });
};
$("assign").onsubmit = (e) => {
  e.preventDefault();
  return run(async () => {
    await api("tower/select/" + room, {
      recipient,
      session: $("session").value,
    });
    $("notice").textContent = "Receiving session assigned.";
  });
};
$("compose").onsubmit = (e) => {
  e.preventDefault();
  return run(async () => {
    if (!input.value.trim()) return;
    pending ??= { body: input.value, key: crypto.randomUUID(), recipient };
    input.readOnly = true;
    $("send").textContent = "Retry same question";
    const result = await api("rooms/" + room + "/messages", pending);
    receiptKey = result.key;
    pending = undefined;
    input.value = "";
    input.readOnly = false;
    $("send").textContent = "Send question";
    await read();
  });
};
$("refresh").onclick = () =>
  run(async () => {
    await list();
    choices();
    await read();
  });
await run(list);
