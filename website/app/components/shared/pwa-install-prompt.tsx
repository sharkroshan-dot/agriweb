"use client";

import { useEffect, useState } from "react";
import { Download, X } from "lucide-react";

type InstallPromptEvent = Event & {
  prompt: () => Promise<void>;
  userChoice: Promise<{ outcome: "accepted" | "dismissed"; platform: string }>;
};

/** Lightweight install affordance for Android/desktop and iOS Home Screen PWAs. */
export function PwaInstallPrompt() {
  const [installEvent, setInstallEvent] = useState<InstallPromptEvent | null>(null);
  const [showIosHelp, setShowIosHelp] = useState(false);
  const [hidden, setHidden] = useState(false);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    const standalone = window.matchMedia("(display-mode: standalone)").matches
      || Boolean((navigator as any).standalone);
    if (standalone) return;

    const ua = navigator.userAgent || "";
    const ios = /iPad|iPhone|iPod/.test(ua)
      || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
    if (ios) setShowIosHelp(true);

    const handlePrompt = (event: Event) => {
      event.preventDefault();
      setInstallEvent(event as InstallPromptEvent);
    };
    window.addEventListener("beforeinstallprompt", handlePrompt);
    window.addEventListener("appinstalled", () => {
      setInstallEvent(null);
      setShowIosHelp(false);
      setHidden(true);
    });
    return () => window.removeEventListener("beforeinstallprompt", handlePrompt);
  }, []);

  if (hidden || (!installEvent && !showIosHelp)) return null;

  const install = async () => {
    if (!installEvent) return;
    setBusy(true);
    try {
      await installEvent.prompt();
      const choice = await installEvent.userChoice;
      if (choice.outcome === "accepted") setHidden(true);
      setInstallEvent(null);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="fixed bottom-4 left-4 z-[80] w-[min(340px,calc(100vw-32px))] rounded-2xl border border-emerald-100 bg-white p-3 shadow-2xl">
      <div className="flex items-start gap-3">
        <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-emerald-50 text-emerald-700">
          <Download className="h-5 w-5" />
        </span>
        <div className="min-w-0 flex-1">
          <p className="text-sm font-bold text-slate-900">Install AgriConnect</p>
          {showIosHelp && !installEvent ? (
            <p className="mt-1 text-xs leading-5 text-slate-600">
              In Safari, tap Share and choose “Add to Home Screen”. Open AgriConnect from the new icon to enable mobile push notifications.
            </p>
          ) : (
            <p className="mt-1 text-xs leading-5 text-slate-600">
              Add AgriConnect to your home screen for an app-like experience and mobile notifications.
            </p>
          )}
          {installEvent && (
            <button
              type="button"
              disabled={busy}
              onClick={() => void install()}
              className="mt-2 rounded-lg bg-emerald-700 px-3 py-1.5 text-xs font-semibold text-white hover:bg-emerald-800 disabled:opacity-60"
            >
              {busy ? "Opening…" : "Install"}
            </button>
          )}
        </div>
        <button type="button" aria-label="Dismiss install prompt" onClick={() => setHidden(true)} className="rounded-md p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-700">
          <X className="h-4 w-4" />
        </button>
      </div>
    </div>
  );
}
