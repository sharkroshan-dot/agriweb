"use client";

import { useEffect, useState } from "react";
import { useSession } from "next-auth/react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useTheme } from "next-themes";
import { Check, Globe, Loader2, Monitor, Moon, Sun } from "lucide-react";
import toast from "react-hot-toast";
import { api } from "../../lib/api/client";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "../ui/card";

type Language = "en" | "ta" | "hi";
type ThemeChoice = "system" | "light" | "dark";
type PreferenceKey = "language" | "theme";

const languageOptions: { value: Language; label: string; nativeLabel: string }[] = [
  { value: "en", label: "English", nativeLabel: "English" },
  { value: "ta", label: "Tamil", nativeLabel: "தமிழ்" },
  { value: "hi", label: "Hindi", nativeLabel: "हिन्दी" },
];

const themeOptions = [
  { value: "system" as const, label: "System", icon: Monitor },
  { value: "light" as const, label: "Light", icon: Sun },
  { value: "dark" as const, label: "Dark", icon: Moon },
];

const copy = {
  en: {
    title: "Workspace Preferences",
    description: "Choose your language and appearance. Changes apply immediately and are saved to your account.",
    language: "Language",
    appearance: "Appearance",
    saving: "Saving...",
    system: "System",
    light: "Light",
    dark: "Dark",
  },
  ta: {
    title: "பணியிட விருப்பங்கள்",
    description: "உங்கள் மொழி மற்றும் தோற்றத்தைத் தேர்ந்தெடுக்கவும். மாற்றங்கள் உடனடியாகப் பயன்படுத்தப்பட்டு உங்கள் கணக்கில் சேமிக்கப்படும்.",
    language: "மொழி",
    appearance: "தோற்றம்",
    saving: "சேமிக்கிறது...",
    system: "கணினி",
    light: "ஒளி",
    dark: "இருள்",
  },
  hi: {
    title: "कार्यस्थान प्राथमिकताएँ",
    description: "अपनी भाषा और रूप चुनें। बदलाव तुरंत लागू होंगे और आपके खाते में सहेजे जाएंगे।",
    language: "भाषा",
    appearance: "दिखावट",
    saving: "सहेजा जा रहा है...",
    system: "सिस्टम",
    light: "हल्का",
    dark: "गहरा",
  },
};

function applyLanguage(language: Language) {
  if (typeof window === "undefined") return;
  window.localStorage.setItem("agriconnect-language", language);
  document.documentElement.lang = language;
  window.dispatchEvent(new CustomEvent("agriconnect-language-change", { detail: language }));
}

export function WorkspacePreferencesCard() {
  const { data: session } = useSession();
  const { theme, setTheme } = useTheme();
  const queryClient = useQueryClient();
  const accessToken = (session as any)?.accessToken;
  const role = String((session?.user as any)?.role || "account").toLowerCase();
  const userKey = String((session?.user as any)?.id || session?.user?.email || "current");
  const [language, setLanguage] = useState<Language>("en");
  const [themeChoice, setThemeChoice] = useState<ThemeChoice>("system");
  const [saving, setSaving] = useState<PreferenceKey | null>(null);

  const { data, isLoading } = useQuery({
    queryKey: ["workspacePreferences", role, userKey],
    queryFn: () => api.get("/settings/mine"),
    enabled: Boolean(accessToken),
    retry: false,
  });

  useEffect(() => {
    const stored = typeof window !== "undefined"
      ? window.localStorage.getItem("agriconnect-language")
      : null;
    const savedLanguage = data?.data?.preferences?.language;
    const nextLanguage: Language =
      savedLanguage === "ta" || savedLanguage === "hi" || savedLanguage === "en"
        ? savedLanguage
        : stored === "ta" || stored === "hi" || stored === "en"
          ? stored
          : "en";
    const savedTheme = data?.data?.preferences?.theme;
    const nextTheme: ThemeChoice =
      savedTheme === "light" || savedTheme === "dark" || savedTheme === "system"
        ? savedTheme
        : theme === "light" || theme === "dark" || theme === "system"
          ? theme
          : "system";

    setLanguage(nextLanguage);
    setThemeChoice(nextTheme);
    applyLanguage(nextLanguage);
    if (theme !== nextTheme) setTheme(nextTheme);
  }, [data?.data?.preferences, setTheme, theme]);

  const updatePreference = async (key: PreferenceKey, value: Language | ThemeChoice) => {
    if (saving) return;
    const previousLanguage = language;
    const previousTheme = themeChoice;

    if (key === "language") {
      const nextLanguage = value as Language;
      setLanguage(nextLanguage);
      applyLanguage(nextLanguage);
    } else {
      const nextTheme = value as ThemeChoice;
      setThemeChoice(nextTheme);
      setTheme(nextTheme);
    }

    setSaving(key);
    try {
      await api.put("/settings/mine", { preferences: { [key]: value } });
      await queryClient.invalidateQueries({ queryKey: ["workspacePreferences", role, userKey] });
      toast.success(key === "language" ? "Language preference updated" : "Appearance updated");
    } catch (error: any) {
      if (key === "language") {
        setLanguage(previousLanguage);
        applyLanguage(previousLanguage);
      } else {
        setThemeChoice(previousTheme);
        setTheme(previousTheme);
      }
      toast.error(error?.message || "Could not save workspace preference");
    } finally {
      setSaving(null);
    }
  };

  const labels = copy[language];

  return (
    <Card className="overflow-hidden rounded-2xl border-slate-200 shadow-sm">
      <CardHeader className="border-b border-slate-100 bg-slate-50/70">
        <CardTitle className="flex items-center gap-2 text-base">
          <Globe className="h-5 w-5 text-emerald-700" />
          {labels.title}
        </CardTitle>
        <CardDescription>
          {labels.description}
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-5 p-5">
        <div>
          <div className="mb-2 flex items-center justify-between gap-2">
            <p className="text-sm font-semibold text-slate-900">{labels.language}</p>
            {saving === "language" ? <span className="text-xs text-emerald-700">{labels.saving}</span> : null}
          </div>
          <div className="grid grid-cols-3 gap-2">
            {languageOptions.map((option) => {
              const active = language === option.value;
              return (
                <button
                  key={option.value}
                  type="button"
                  disabled={Boolean(saving) || isLoading}
                  aria-pressed={active}
                  onClick={() => void updatePreference("language", option.value)}
                  className={`flex min-h-11 items-center justify-center gap-1.5 rounded-lg border px-2 py-2 text-xs font-semibold transition disabled:cursor-wait disabled:opacity-60 ${active ? "border-emerald-400 bg-emerald-50 text-emerald-800 ring-1 ring-emerald-300" : "border-slate-200 bg-white text-slate-700 hover:border-emerald-300 hover:bg-emerald-50/50"}`}
                >
                  {active ? <Check className="h-3.5 w-3.5" /> : null}
                  <span>{option.nativeLabel}</span>
                </button>
              );
            })}
          </div>
        </div>

        <div>
          <div className="mb-2 flex items-center justify-between gap-2">
            <p className="text-sm font-semibold text-slate-900">{labels.appearance}</p>
            {saving === "theme" ? <span className="text-xs text-emerald-700">{labels.saving}</span> : null}
          </div>
          <div className="grid grid-cols-3 gap-2">
            {themeOptions.map(({ value, label, icon: Icon }) => {
              const active = themeChoice === value;
              return (
                <button
                  key={value}
                  type="button"
                  disabled={Boolean(saving) || isLoading}
                  aria-pressed={active}
                  onClick={() => void updatePreference("theme", value)}
                  className={`flex min-h-16 flex-col items-center justify-center gap-1.5 rounded-lg border px-2 py-2 text-xs font-semibold transition disabled:cursor-wait disabled:opacity-60 ${active ? "border-emerald-400 bg-emerald-50 text-emerald-800 ring-1 ring-emerald-300" : "border-slate-200 bg-white text-slate-700 hover:border-emerald-300 hover:bg-emerald-50/50"}`}
                >
                  <Icon className="h-4 w-4" />
                  {labels[value]}
                </button>
              );
            })}
          </div>
        </div>
      </CardContent>
    </Card>
  );
}
