"use client";

import { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";
import { useSession } from "next-auth/react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../../lib/api/client";
import { AppLanguage, translateUiText } from "../../lib/i18n/translations";

type LanguageContextValue = {
  language: AppLanguage;
  setLanguage: (language: AppLanguage) => void;
};

const LanguageContext = createContext<LanguageContextValue>({
  language: "en",
  setLanguage: () => undefined,
});

const isAppLanguage = (value: unknown): value is AppLanguage =>
  value === "en" || value === "ta" || value === "hi";

const TEXT_NODE_SKIP = new Set(["SCRIPT", "STYLE", "NOSCRIPT", "TEXTAREA", "INPUT", "CODE", "PRE"]);

type OriginalValue = { source: string; applied: string };
const textOriginals = new WeakMap<Text, OriginalValue>();
const attributeOriginals = new WeakMap<Element, Map<string, OriginalValue>>();
const TRANSLATABLE_ATTRIBUTES = ["placeholder", "title", "aria-label", "aria-description", "alt"];

function shouldSkipTextNode(node: Text): boolean {
  const parent = node.parentElement;
  if (!parent) return true;
  if (parent.isContentEditable || parent.closest("[data-no-translate='true']")) return true;
  return Boolean(parent.closest("script,style,noscript,textarea,input,code,pre"));
}

function translateTextNode(node: Text, language: AppLanguage) {
  if (shouldSkipTextNode(node)) return;
  const current = node.nodeValue || "";
  if (!current.trim()) return;

  const previous = textOriginals.get(node);
  const source = previous && current === previous.applied ? previous.source : current;
  const next = translateUiText(source, language);
  textOriginals.set(node, { source, applied: next });
  if (next !== current) node.nodeValue = next;
}

function translateAttributes(element: Element, language: AppLanguage) {
  if (element.closest("[data-no-translate='true']")) return;
  let originals = attributeOriginals.get(element);
  if (!originals) {
    originals = new Map<string, OriginalValue>();
    attributeOriginals.set(element, originals);
  }

  for (const attribute of TRANSLATABLE_ATTRIBUTES) {
    if (!element.hasAttribute(attribute)) continue;
    const current = element.getAttribute(attribute) || "";
    if (!current.trim()) continue;
    const previous = originals.get(attribute);
    const source = previous && current === previous.applied ? previous.source : current;
    const next = translateUiText(source, language);
    originals.set(attribute, { source, applied: next });
    if (next !== current) element.setAttribute(attribute, next);
  }
}

function translateSubtree(root: Node, language: AppLanguage) {
  const ownerDocument = root.ownerDocument || document;
  if (root.nodeType === Node.TEXT_NODE) {
    translateTextNode(root as Text, language);
    return;
  }

  if (root.nodeType === Node.ELEMENT_NODE) {
    translateAttributes(root as Element, language);
  }

  const walker = ownerDocument.createTreeWalker(root, NodeFilter.SHOW_TEXT | NodeFilter.SHOW_ELEMENT);
  let current: Node | null = walker.currentNode;
  while (current) {
    if (current.nodeType === Node.TEXT_NODE) {
      translateTextNode(current as Text, language);
    } else if (current.nodeType === Node.ELEMENT_NODE) {
      translateAttributes(current as Element, language);
    }
    current = walker.nextNode();
  }
}

export function AppLanguageProvider({ children }: { children: React.ReactNode }) {
  const { data: session, status } = useSession();
  const role = String((session?.user as any)?.role || "").toLowerCase();
  const userKey = String((session?.user as any)?.id || session?.user?.email || "anonymous");
  const accessToken = (session as any)?.accessToken;
  const [language, setLanguageState] = useState<AppLanguage>("en");

  const { data: settingsData } = useQuery({
    queryKey: ["workspacePreferences", role, userKey],
    queryFn: () => api.get("/settings/mine"),
    enabled: status === "authenticated" && Boolean(accessToken) && Boolean(role),
    retry: false,
  });

  const setLanguage = useCallback((next: AppLanguage) => {
    setLanguageState(next);
    if (typeof window !== "undefined") {
      window.localStorage.setItem("agriconnect-language", next);
      document.documentElement.lang = next;
      window.dispatchEvent(new CustomEvent("agriconnect-language-change", { detail: next }));
    }
  }, []);

  useEffect(() => {
    const stored = window.localStorage.getItem("agriconnect-language");
    if (isAppLanguage(stored)) {
      setLanguageState(stored);
      document.documentElement.lang = stored;
    }
  }, []);

  useEffect(() => {
    const saved = settingsData?.data?.preferences?.language;
    if (isAppLanguage(saved)) setLanguage(saved);
  }, [settingsData?.data?.preferences?.language, setLanguage]);

  useEffect(() => {
    const handleLanguageEvent = (event: Event) => {
      const requested = (event as CustomEvent<unknown>).detail;
      if (isAppLanguage(requested)) setLanguageState(requested);
    };
    window.addEventListener("agriconnect-language-change", handleLanguageEvent);
    return () => window.removeEventListener("agriconnect-language-change", handleLanguageEvent);
  }, []);

  useEffect(() => {
    document.documentElement.lang = language;
    if (!document.body) return;

    translateSubtree(document.body, language);
    const observer = new MutationObserver((mutations) => {
      for (const mutation of mutations) {
        if (mutation.type === "characterData" && mutation.target.nodeType === Node.TEXT_NODE) {
          translateTextNode(mutation.target as Text, language);
        }
        for (const addedNode of Array.from(mutation.addedNodes || [])) {
          translateSubtree(addedNode, language);
        }
        if (mutation.type === "attributes" && mutation.target.nodeType === Node.ELEMENT_NODE) {
          translateAttributes(mutation.target as Element, language);
        }
      }
    });

    observer.observe(document.body, {
      subtree: true,
      childList: true,
      characterData: true,
      attributes: true,
      attributeFilter: TRANSLATABLE_ATTRIBUTES,
    });
    return () => observer.disconnect();
  }, [language]);

  const value = useMemo(() => ({ language, setLanguage }), [language, setLanguage]);
  return <LanguageContext.Provider value={value}>{children}</LanguageContext.Provider>;
}

export function useAppLanguage() {
  return useContext(LanguageContext);
}
