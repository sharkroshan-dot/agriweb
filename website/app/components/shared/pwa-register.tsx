"use client";

import { useEffect } from "react";

/** Register the same-origin service worker required for installed PWA and Web Push. */
export function PwaRegister() {
  useEffect(() => {
    if (!("serviceWorker" in navigator)) return;
    if (window.location.protocol !== "https:" && window.location.hostname !== "localhost") return;
    let cancelled = false;
    navigator.serviceWorker.register("/sw.js", { scope: "/" }).catch((error) => {
      if (!cancelled) console.error("AgriConnect service worker registration failed", error);
    });
    return () => { cancelled = true; };
  }, []);

  return null;
}
