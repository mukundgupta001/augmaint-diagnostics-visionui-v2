import React, { useEffect, useState } from "react";
import SelfAnalysis from "./SelfAnalysis.jsx";
import Chat from "./Chat.jsx";
import Approvals from "./Approvals.jsx";
import { api, getMe } from "./api.js";

// Shops of the local trial (platform DB: iot-msil-shop / plant / location, checked 2026-12-16). Embedded in the
// Augmaint shell, the shell's own Site / Location / Plant / Shop selection is used instead.
export const TRIAL_SHOPS = [
  { id: 7, name: "MC-GP5", plant: "PLT-GP1", location: "Gurgaon Powertrain" },
  { id: 17, name: "MC-MP2", plant: "Engine", location: "Manesar Powertrain" },
  { id: 31, name: "CAS-MP", plant: "Engine", location: "Manesar Powertrain" },
];
const pickShop = (id) => TRIAL_SHOPS.find((s) => String(s.id) === String(id));

// Stand-alone shell that mimics the Augmaint header (Figma). Embedded in Augmaint, only <SelfAnalysis> + <Chat> render.
export default function App({ embedded = false, shell = {} }) {
  const [shop, setShop] = useState(() => {
    if (embedded) return { id: shell.shopId, name: shell.shopName || "", plant: shell.plant || "", location: shell.location || "" };
    const want = new URLSearchParams(location.search).get("shop") || localStorage.getItem("aug_shop") || shell.shopId || 7;
    return pickShop(want) || TRIAL_SHOPS[0];
  });
  useEffect(() => { if (!embedded) localStorage.setItem("aug_shop", String(shop.id)); }, [shop.id]);
  const locations = [...new Set(TRIAL_SHOPS.map((s) => s.location))];
  const choose = (s) => { if (s && s.id !== shop.id) { setShop(s); setCtx({ shop_id: s.id, shop_name: s.name }); window.__augChatSid = null; } };
  const [ctx, setCtx] = useState({ shop_id: shop.id, shop_name: shop.name });   // screen context shared with the chat
  // Embedded: the shell's shop id can differ from the masters (dev / UAT have their own ids), so match the shop by NAME.
  useEffect(() => {
    if (!embedded || !shop.name) return;
    const norm = (s) => String(s || "").toUpperCase().replace(/[^A-Z0-9]/g, "");
    api.filters().then((f) => {
      const hit = (f.shops || []).find((s) => norm(s.shop_name) === norm(shop.name));
      if (hit && String(hit.shop_id) !== String(shop.id)) {
        setShop((s) => ({ ...s, id: hit.shop_id, plant: s.plant || hit.plant }));
        setCtx({ shop_id: hit.shop_id, shop_name: hit.shop_name });
      }
    }).catch(() => {});
  }, [embedded, shop.name]);
  const [inbox, setInbox] = useState(false);
  const [me, setMe] = useState(null);
  useEffect(() => { getMe().then(setMe); }, []);

  return (
    <div className={`aug ${embedded ? "embedded" : ""}`}>
      {!embedded && (
        <>
          <header className="topbar">
            <div className="brand">
              <svg width="18" height="18" viewBox="0 0 18 18" aria-hidden="true">{[0, 6, 12].flatMap((x) => [0, 6, 12].map((y) =>
                <rect key={`${x}${y}`} x={x} y={y} width="4" height="4" rx="1" fill="#1c1f8a" />))}</svg>
              <span className="logo"><i>◐</i><b>IoT SPACE</b><sup>™</sup></span>
            </div>
            <div className="brand-center"><span className="ms">S</span> MARUTI SUZUKI</div>
            <div className="top-right">
              <span className="ti" title="Home">⌂</span><span className="ti" title="Messages">✉</span>
              {me?.permissions?.approve && <button className="ti inbox" title={`Requests (your role: ${me.role})`} onClick={() => setInbox(true)}>☑ Requests</button>}
              <span className="user">{shell.user} <span className="av">👤</span> ⌄</span>
            </div>
          </header>
          <div className="crumbs">
            <span>Dashboard- AugMaint &nbsp;›&nbsp; Analysis: Self Analysis</span>
            <div className="loc">
              <span className="pill">Site: <b>MSIL</b> <em>⌄</em></span>
              <label className="pill sel">Location:
                <select aria-label="Location" value={shop.location} onChange={(e) => choose(TRIAL_SHOPS.find((s) => s.location === e.target.value))}>
                  {locations.map((l) => <option key={l} value={l}>{l}</option>)}</select></label>
              <span className="pill">Plant: <b>{shop.plant}</b></span>
              <label className="pill sel">Shop:
                <select aria-label="Shop" value={shop.id} onChange={(e) => choose(pickShop(e.target.value))}>
                  {TRIAL_SHOPS.filter((s) => s.location === shop.location).map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}</select></label>
            </div>
          </div>
          <nav className="tabs">
            <h2>AugMaint</h2>
            {["DASHBOARD", "ANALYSIS", "INSIGHTS", "REPORTS", "LIFECYCLE MANAGEMENT", "MASTER"].map((t) => (
              <span key={t} className={t === "ANALYSIS" ? "tab on" : "tab"}>{t}{t !== "DASHBOARD" && <em> ⌄</em>}</span>
            ))}
            <span className="sp" />
            <button className="btn primary grease" title="Part of the Augmaint app (not in this demo)">Grease Application</button>
            <label className="search">⌕<input placeholder="Search" /></label>
            <span className="info" title="Self Analysis: pick filters, Run, open a machine, then an alarm.">i</span>
          </nav>
        </>
      )}
      <SelfAnalysis key={shop.id} shop={shop} onContext={(c) => setCtx({ shop_id: shop.id, shop_name: shop.name, ...c })} />
      <Chat context={ctx} />
      {inbox && <Approvals onClose={() => setInbox(false)} />}
    </div>
  );
}
