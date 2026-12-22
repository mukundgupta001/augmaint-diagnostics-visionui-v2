import React from "react";
import { createRoot } from "react-dom/client";
import App from "./App.jsx";
import Chat from "./Chat.jsx";
import { configureApi } from "./api.js";
import css from "./styles.css?inline";

// Embed build for the Augmaint shell (msil-iot-ui-augmaint). The shell loads this file and calls:
//   mount(el, params)      the full "Augmaint AI Diagnostic" page
//   mountChat(el, params)  only the floating chat bot, shown on every Augmaint screen
// params: { apiBase, getToken, user, role, shopId, shopName, plant }
// Everything renders inside a shadow root, so our styles never touch the shell and the shell's styles never touch ours.
const cfg = (p) => configureApi({ baseUrl: p.apiBase || "", user: p.user, getToken: p.getToken, role: p.role || "" });
// :host all: initial = nothing of the Augmaint page (font size 7px on html, MUI line heights) leaks into the screen.
const scoped = ":host { all: initial; display: block; }\n" + css.replace(/:root\s*\{/g, ":host, .aug {").replace(/(^|\n)body\s*\{/g, "$1.aug {").replace(/body\.resizing/g, ".aug.resizing");

function shadowRoot(el) {
  const sr = el.shadowRoot || el.attachShadow({ mode: "open" });
  sr.innerHTML = "";
  const st = document.createElement("style"); st.textContent = scoped; sr.appendChild(st);
  const box = document.createElement("div"); sr.appendChild(box);
  return box;
}

export function mount(el, params = {}) {
  cfg(params);
  const root = createRoot(shadowRoot(el));
  root.render(<App embedded shell={params} />);
  return () => root.unmount();
}

export function mountChat(el, params = {}) {
  cfg(params);
  const root = createRoot(shadowRoot(el));
  root.render(<div className="aug aug-chat-only"><Chat context={{ shop_id: params.shopId, shop_name: params.shopName || "" }} /></div>);
  return () => root.unmount();
}
