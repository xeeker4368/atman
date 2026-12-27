// Drives the real app.js with a stand-in page and a server whose answers are released by hand.
// Run by tests/test_chat_page_js.py:  node chat_page.mjs APP_JS SCENARIO  -> one JSON line.
import { pathToFileURL } from "node:url";

class Node {
  constructor(tag) { Object.assign(this, { tag, children: [], hidden: true, value: "", text: "", listeners: {}, className: "" }); }
  get classList() { return { add: (c) => { this.className += ` ${c}`; } }; }
  get textContent() { return this.text + this.children.map((c) => c.textContent).join(" "); }
  set textContent(t) { this.children = []; this.text = String(t); }
  set innerHTML(t) { this.textContent = t; }
  append(...nodes) { this.children.push(...nodes); }
  replaceChildren(...nodes) { this.text = ""; this.children = nodes; }
  setAttribute() {}
  focus() {}
  addEventListener(name, fn) { this.listeners[name] = fn; }
  fire(name) { return this.listeners[name]({ preventDefault() {} }); }
  querySelector(sel) { return this.children.find((c) => ` ${c.className} `.includes(` ${sel.slice(1)} `)); }
}
const page = {};
const $ = (id) => (page[id] ??= new Node(id));
globalThis.document = { getElementById: $, createElement: (tag) => new Node(tag) };
const session = { "anam.session": "a-token" };
globalThis.sessionStorage = { getItem: (k) => session[k] ?? null, setItem: (k, v) => { session[k] = v; }, removeItem: (k) => { delete session[k]; } };

const sent = [];
let listed = [];
const held = {}; // path -> function that answers it
globalThis.fetch = (path, options = {}) => new Promise((resolve) => {
  const answer = (status, body) => resolve({ ok: status < 400, status, json: async () => body });
  if (path === "/api/me") return answer(200, { name: "Lyle", role: "user" });
  if (path === "/api/conversations") return answer(200, listed);
  if (options.method === "POST") sent.push(JSON.parse(options.body));
  held[path] = answer;
});
const settle = () => new Promise((r) => setTimeout(r, 5));
const row = (id, preview) => ({ id, started_at: "2026-12-26T12:00:00Z", ended_at: null, preview, preview_cut: false });
const history = (id, text) => ({ id, ended_at: null, messages: [{ role: "user", content: text, timestamp: "2026-12-26T12:00:00Z" }] });
const click = (n) => $("conversation-list").children[n].children[0].fire("click");
const send = (text) => { $("message-input").value = text; $("send-form").fire("submit"); };
const see = () => ({ pane: $("messages").textContent, error: $("send-error").hidden ? "" : $("send-error").textContent, box: $("message-input").value, sent });

const scenarios = {
  async clicks_answered_out_of_order() {
    click(0); click(1); await settle();
    held["/api/conversations/b/messages"](200, history("b", "BEE")); await settle();
    held["/api/conversations/a/messages"](200, history("a", "AYE")); await settle();
    send("to which?"); await settle();
  },
  async new_conversation_while_one_loads() {
    click(0); await settle(); $("new-button").fire("click");
    held["/api/conversations/a/messages"](200, history("a", "AYE")); await settle();
  },
  async a_message_sent_while_one_loads() {
    click(0); await settle(); send("hello"); await settle();
    held["/api/conversations/a/messages"](200, history("a", "AYE")); await settle();
  },
  async a_late_error_for_a_conversation_no_longer_wanted() {
    click(0); click(1); await settle();
    held["/api/conversations/b/messages"](200, history("b", "BEE")); await settle();
    held["/api/conversations/a/messages"](500, { detail: "STALE" }); await settle();
  },
  async saved_but_not_answered_in_a_new_conversation() {
    send("remember the milk"); await settle();
    listed = [row("new", "remember the milk"), ...listed];
    held["/api/chat"](503, { detail: "the model is down" }); await settle();
    const after = see(); after.sent = [...sent];
    send("please answer"); await settle();
    return { ...see(), after };
  },
  async not_saved_so_the_words_stay() {
    send("remember the milk"); await settle();
    held["/api/chat"](409, { detail: "a reply is already being written" }); await settle();
  },
};
listed = [row("a", "first"), row("b", "second")];
await import(pathToFileURL(process.argv[2]));
await settle();
const extra = await scenarios[process.argv[3]]();
console.log(JSON.stringify(extra ?? see()));
