import React, { useCallback, useEffect, useRef, useState } from "react";

// Width that the user can drag, saved per browser (localStorage). Double-click the handle = default width.
export function useWidth(key, def, min, max) {
  const [w, setW] = useState(() => {
    const v = Number(localStorage.getItem(`aug_w_${key}`));
    return v >= min && v <= max ? v : def;
  });
  useEffect(() => { localStorage.setItem(`aug_w_${key}`, String(w)); }, [key, w]);
  const clamp = useCallback((v) => Math.round(Math.min(max, Math.max(min, v))), [min, max]);
  return [w, (v) => setW(clamp(v)), () => setW(def)];
}

// Vertical drag handle. side="right": the panel to the RIGHT of the handle has the width (drag left = wider).
export default function Splitter({ width, setWidth, reset, side = "right", title = "Drag to resize · double-click to reset" }) {
  const start = useRef(null);
  const [drag, setDrag] = useState(false);
  useEffect(() => {
    if (!drag) return undefined;
    const move = (e) => {
      const x = e.touches ? e.touches[0].clientX : e.clientX;
      const dx = x - start.current.x;
      setWidth(start.current.w + (side === "right" ? -dx : dx));
      e.preventDefault();
    };
    const up = () => setDrag(false);
    window.addEventListener("mousemove", move);
    window.addEventListener("mouseup", up);
    window.addEventListener("touchmove", move, { passive: false });
    window.addEventListener("touchend", up);
    document.body.classList.add("resizing");
    return () => {
      window.removeEventListener("mousemove", move); window.removeEventListener("mouseup", up);
      window.removeEventListener("touchmove", move); window.removeEventListener("touchend", up);
      document.body.classList.remove("resizing");
    };
  }, [drag, side, setWidth]);
  const begin = (e) => { start.current = { x: e.touches ? e.touches[0].clientX : e.clientX, w: width }; setDrag(true); };
  const key = (e) => {
    const step = e.shiftKey ? 40 : 10;
    if (e.key === "ArrowLeft") setWidth(width + (side === "right" ? step : -step));
    if (e.key === "ArrowRight") setWidth(width + (side === "right" ? -step : step));
  };
  return (
    <div className={`splitter ${drag ? "on" : ""}`} role="separator" aria-orientation="vertical" tabIndex={0} title={title}
      onMouseDown={begin} onTouchStart={begin} onDoubleClick={reset} onKeyDown={key}>
      <span />
    </div>
  );
}
