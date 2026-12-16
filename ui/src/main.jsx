import React from "react";
import { createRoot } from "react-dom/client";
import App from "./App.jsx";
import { configureApi } from "./api.js";
import "./styles.css";

// Augmaint micro-frontend entry: the shell calls mount(el, params) with the selected shop and the user token.
export function mount(el, params = {}) {
  // role: from the shell's RBAC (never from the URL when embedded)
  configureApi({ baseUrl: params.apiBase || "", user: params.user, getToken: params.getToken, role: params.role || "" });
  const root = createRoot(el);
  root.render(<App embedded shell={params} />);
  return () => root.unmount();
}

// Stand-alone (local demo): render with a simple header that mimics the shell.
const el = document.getElementById("root");
if (el) {
  const user = new URLSearchParams(location.search).get("user") || localStorage.getItem("aug_user") || "local-user";
  configureApi({ user });
  createRoot(el).render(<App shell={{ user, shopId: 7, shopName: "MC-GP5", plant: "PLT-GP1" }} />);
}
