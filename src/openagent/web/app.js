const $ = (id) => document.getElementById(id);
const input = document.querySelector("textarea");
const main = document.querySelector("main");
let identity, current, membership, parent, pending, receiptKey;
let directory = [],
  rooms = [],
  search = "",
  branching = false,
  busy = false;
let queue = Promise.resolve(),
  rendered = "",
  navState = "";

function resetSend() {
  pending = undefined;
  input.readOnly = false;
  $("target").disabled = false;
  $("send").textContent = recipient() ? "Send question" : "Post message";
}
function clearRoom() {
  current = undefined;
  receiptKey = undefined;
  membership = undefined;
  parent = undefined;
  rendered = "";
  search = "";
  branching = false;
  input.value = "";
  $("title").textContent = "Your inbox";
  $("term").value = "";
  $("clear").hidden = true;
  $("messages").replaceChildren();
  $("compose").hidden = true;
  $("assign").hidden = true;
  $("tools").hidden = true;
  $("manage").open = false;
  $("cancel").hidden = true;
  $("people").textContent = "Members";
  $("roster").textContent = "";
  for (const id of ["target", "candidate", "session", "member"]) {
    $(id).replaceChildren();
    delete $(id).dataset.options;
  }
  $("receipt").textContent = "Communication only";
  resetSend();
}
function refusal(status, code) {
  if (status === 401) {
    clearRoom();
    $("rooms").replaceChildren();
    $("agent").replaceChildren();
    $("identity").textContent = "Signed out";
    navState = "";
    return "Sign in through your approved identity provider.";
  }
  if (code === "reconcile")
    return "Retry window closed. Check the original receipt before sending again.";
  if (code === "resync")
    return "History changed. Refresh to load the current conversation.";
  if (status === 404) {
    // The room list may have been read just before access was revoked.
    rooms = rooms.filter((room) => room.id !== current?.id);
    clearRoom();
    showRooms();
  }
  if (status === 422) resetSend();
  return "This operation is unavailable. Refresh to check your access.";
}

async function api(path, data, params) {
  const segments = path.split("/");
  if (!segments.every((segment) => /^[a-zA-Z0-9-]+$/.test(segment)))
    throw new Error("Invalid conversation path.");
  const url = new URL("/api/" + path, location.origin);
  if (params) url.search = params.toString();
  const response = await fetch(url, {
    mode: "same-origin",
    redirect: "error",
    headers: {
      "X-API-Major": "1",
      "X-Authorization-Profile": "bound-v1",
      "Content-Type": "application/json",
    },
    method: data ? "POST" : "GET",
    body: data ? JSON.stringify(data) : undefined,
    signal: AbortSignal.timeout(10000),
  });
  const result = await response.json();
  if (!response.ok) throw new Error(refusal(response.status, result.error));
  return result;
}
function run(action, background = false) {
  if (background && busy) return queue;
  if (!background) main.inert = true;
  busy = true;
  queue = queue
    .then(async () => {
      if (!background) $("notice").textContent = "";
      await action();
    })
    .catch((error) => {
      $("notice").textContent = error.message;
    })
    .finally(() => {
      main.inert = false;
      busy = false;
    });
  return queue;
}
function button(text, action) {
  const element = document.createElement("button");
  element.type = "button";
  element.textContent = text;
  element.onclick = () => run(action);
  return element;
}
function options(id, values) {
  const select = $(id);
  const prior = select.value;
  const signature = JSON.stringify(values);
  if (
    select.dataset.options !== signature ||
    select.options.length !== values.length
  ) {
    select.replaceChildren(
      ...values.map(([value, label]) => new Option(label ?? value, value)),
    );
    select.dataset.options = signature;
    if (values.some(([value]) => prior === value)) select.value = prior;
  }
}
function guardSend() {
  if (pending)
    throw new Error("Resolve the pending send before switching conversations.");
}
function invitation(room) {
  const box = document.createElement("div");
  box.className = "invitation";
  const title = document.createElement("strong");
  title.textContent = room.title;
  box.append(title, document.createElement("br"));
  for (const action of room.state === "invited"
    ? ["accept", "decline"]
    : ["join"]) {
    box.append(
      button(action[0].toUpperCase() + action.slice(1), async () => {
        guardSend();
        await api("rooms/" + room.id + "/membership", { action });
        if (action === "decline") await list();
        else await openRoom(room.id);
      }),
    );
  }
  return box;
}
function showRooms() {
  const signature = JSON.stringify([current?.id, rooms]);
  if (navState === signature) return;
  navState = signature;
  $("rooms").replaceChildren();
  for (const room of rooms) {
    if (room.state !== "joined") {
      $("rooms").append(invitation(room));
      continue;
    }
    const btn = button(room.title, () => openRoom(room.id));
    btn.setAttribute("aria-current", String(room.id === current?.id));
    btn.title = room.closed ? "Archived" : room.kind;
    $("rooms").append(btn);
  }
}
function showPresence() {
  const agent = directory.find((item) => item.name === $("agent").value);
  $("presence").textContent = agent?.sessions.length
    ? "Online · " + agent.sessions.map((s) => s.runtime).join(", ")
    : "Offline · questions wait for a session";
}
async function list() {
  const [user, agents, visible] = await Promise.all([
    api("rooms/participants"),
    api("tower/discover"),
    api("rooms"),
  ]);
  if (identity && user.name !== identity.name) clearRoom();
  identity = user;
  directory = agents;
  rooms = visible;
  $("identity").textContent = user.name;
  $("general").hidden =
    !user.operator || rooms.some((r) => r.kind === "general");
  options(
    "agent",
    directory.map((a) => [a.name]),
  );
  $("new").disabled = !directory.length;
  showPresence();
  showRooms();
}
function recipient() {
  if (current?.kind === "direct") return current.peer;
  return $("target").value || undefined;
}
function choices() {
  const sessions =
    directory.find((a) => a.name === recipient())?.sessions ?? [];
  $("assign").hidden =
    sessions.length < 2 ||
    !membership?.owner ||
    !identity.operator ||
    current.closed;
  options(
    "session",
    sessions.map((s) => [s.session_id, s.runtime + " · " + s.session_id]),
  );
  if (!pending) resetSend();
}
function members() {
  const { members: joined, owner } = membership;
  $("people").textContent = "Members (" + joined.length + ")";
  $("roster").textContent = joined.join(", ");
  const guests = joined.filter((name) => name !== identity.name);
  const available = [
    ...identity.people,
    ...directory.map((a) => a.name),
  ].filter((n) => !joined.includes(n));
  options(
    "candidate",
    available.map((n) => [n]),
  );
  options(
    "member",
    guests.map((n) => [n]),
  );
  $("invite").hidden =
    !owner || !available.length || current.kind === "direct" || current.closed;
  $("remove").hidden = !owner || !guests.length;
  $("archive").hidden = !owner || current.closed;
  $("leave").hidden = owner;
  $("target").hidden = current.kind === "direct";
  const agents = directory.filter((a) => joined.includes(a.name));
  options("target", [
    ["", "Post to room"],
    ...agents.map((a) => [a.name, "Ask " + a.name]),
  ]);
  choices();
}
function setParent(item) {
  parent = item?.id;
  $("cancel").hidden = !parent;
  if (parent) $("cancel").textContent = "Reply to #" + item.seq + " · Cancel";
  input.focus();
}
function display(item, parents) {
  const article = document.createElement("article");
  if (item.author === identity.name) article.className = "mine";
  const author = document.createElement("b");
  author.textContent = item.author + " · #" + item.seq;
  const body = document.createElement("p");
  body.textContent = item.body;
  if (item.parent) {
    const label = document.createElement("small");
    label.textContent = parents.has(item.parent)
      ? "Reply to #" + parents.get(item.parent)
      : "Thread reply";
    article.append(label);
  }
  article.append(author, body);
  if (!current.closed) {
    const reply = button("Reply", () => setParent(item));
    reply.className = "quiet";
    article.append(reply);
  }
  return article;
}
async function history() {
  const messages = $("messages");
  const params = new URLSearchParams({ limit: "50", query: search });
  const items = [];
  let page;
  do {
    page = await api("rooms/" + current.id + "/messages", undefined, params);
    items.push(...page.items);
    if (page.next) params.set("after", page.next);
  } while (page.items.length === 50);
  const signature = JSON.stringify([
    current.closed,
    search,
    items.map((item) => item.id),
  ]);
  if (signature === rendered) return;
  const parents = new Map(items.map((i) => [i.id, i.seq]));
  const atBottom =
    messages.scrollHeight - messages.scrollTop - messages.clientHeight < 42;
  messages.replaceChildren(...items.map((item) => display(item, parents)));
  if (!items.length)
    messages.textContent = search
      ? "No matching messages."
      : "No messages yet.";
  if (atBottom || !rendered) messages.scrollTop = messages.scrollHeight;
  rendered = signature;
  if (page.next && !search)
    await api("rooms/" + current.id + "/confirm/" + page.next, {});
}
async function showReceipt() {
  if (!receiptKey) return;
  const r = await api("rooms/" + current.id + "/receipt/" + receiptKey);
  const labels = ["Accepted"];
  if (r.delivered !== null) labels.push("Delivered");
  if (r.acknowledged !== null) labels.push("Acknowledged");
  if (r.answer) labels.push("Answered");
  else if (r.expired) labels.push("Expired");
  else if (r.delivered === null) labels.push("Pending");
  $("receipt").textContent = labels.join(" · ");
}
async function refresh() {
  await list();
  if (!current) return;
  const visible = rooms.find(
    (r) => r.id === current.id && r.state === "joined",
  );
  if (!visible) {
    clearRoom();
    return;
  }
  current = visible;
  membership = await api("rooms/" + current.id + "/members");
  members();
  await history();
  await showReceipt();
  $("tools").hidden = false;
  $("compose").hidden =
    current.closed || (current.kind === "direct" && !current.peer);
}
async function openRoom(id) {
  guardSend();
  clearRoom();
  current = { id };
  await refresh();
  if (current) $("title").textContent = current.title;
}
function submit(id, action) {
  $(id).onsubmit = (event) => {
    event.preventDefault();
    return run(action);
  };
}
async function change(action, target) {
  guardSend();
  await api("rooms/" + current.id + "/membership", { action, target });
  await refresh();
  $("notice").textContent =
    action === "invite" ? "Invitation sent." : "Membership updated.";
}
function audience() {
  const general = $("kind").value === "general";
  $("name").readOnly = general;
  $("name").value = general ? "General" : "";
}
$("kind").onchange = audience;
$("agent").onchange = showPresence;
$("target").onchange = choices;
$("refresh").onclick = () => run(refresh);
$("cancel").onclick = () => setParent();
$("clear").onclick = () =>
  run(async () => {
    search = "";
    $("term").value = "";
    $("clear").hidden = true;
    await history();
  });
$("leave").onclick = () => run(() => change("leave"));
$("archive").onclick = () => run(() => change("archive"));
$("branch").onclick = () => {
  branching = true;
  $("create").open = true;
  $("kind").value = "private";
  $("kind").disabled = true;
  audience();
  $("name").focus();
};
$("create").ontoggle = () => {
  if (!$("create").open) {
    branching = false;
    $("kind").disabled = false;
  }
};
submit("invite", () => change("invite", $("candidate").value));
submit("remove", () => change("revoke", $("member").value));
submit("search", async () => {
  search = $("term").value.trim();
  $("clear").hidden = !search;
  await history();
});
submit("create-room", async () => {
  guardSend();
  const data = { title: $("name").value, kind: $("kind").value };
  if (branching) data.parent = current.id;
  const created = await api("rooms", data);
  $("create").open = false;
  $("kind").value = "private";
  audience();
  await openRoom(created.room);
});
submit("start", async () => {
  guardSend();
  const peer = $("agent").value;
  const { room } = await api("rooms", {
    title: "Chat with " + peer,
    kind: "direct",
    peer,
  });
  await openRoom(room);
});
submit("assign", async () => {
  await api("tower/select/" + current.id, {
    recipient: recipient(),
    session: $("session").value,
  });
  $("notice").textContent = "Receiving session assigned.";
});
submit("compose", async () => {
  if (!input.value.trim()) return;
  pending ??= {
    body: input.value,
    key: crypto.randomUUID(),
    recipient: recipient(),
    parent,
  };
  input.readOnly = true;
  $("target").disabled = true;
  $("send").textContent = "Retry same question";
  const result = await api("rooms/" + current.id + "/messages", pending);
  receiptKey = pending.recipient ? result.key : undefined;
  input.value = "";
  setParent();
  resetSend();
  $("receipt").textContent = "Accepted";
  search = "";
  $("term").value = "";
  $("clear").hidden = true;
  await refresh();
});
await run(refresh);
setInterval(() => {
  if (!document.hidden && !busy && !pending) void run(refresh, true);
}, 2000);
