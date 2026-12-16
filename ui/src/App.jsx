import React, { useEffect, useState } from "react";
import SelfAnalysis from "./SelfAnalysis.jsx";
import Chat from "./Chat.jsx";
import Approvals from "./Approvals.jsx";
import { getMe } from "./api.js";

// Stand-alone shell that mimics the Augmaint header (Figma). Embedded in Augmaint, only <SelfAnalysis> + <Chat> render.
export default function App({ embedded = false, shell = {} }) {
  const [shop] = useState({ id: shell.shopId ?? 7, name: shell.shopName || "MC-GP5", plant: shell.plant || "PLT-GP1" });
  const [ctx, setCtx] = useState({ shop_id: shop.id });   // screen context shared with the chat
  const [inbox, setInbox] = useState(false);
  const [me, setMe] = useState(null);
  useEffect(() => { getMe().then(setMe); }, []);

  return (
    <div className="aug">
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
              <span className="pill">Location: <b>Gurgaon Powertrain</b> <em>⌄</em></span>
              <span className="pill">Plant: <b>{shop.plant}</b> <em>⌄</em></span>
              <span className="pill">Shop: <b>{shop.name}</b> <em>⌄</em></span>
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
      <SelfAnalysis shop={shop} onContext={(c) => setCtx({ shop_id: shop.id, ...c })} />
      <Chat context={ctx} />
      {inbox && <Approvals onClose={() => setInbox(false)} />}
    </div>
  );
}
