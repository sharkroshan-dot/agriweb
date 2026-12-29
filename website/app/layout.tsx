import type { Metadata } from "next";
import { Inter } from "next/font/google";
import { Toaster } from "react-hot-toast";
import { Providers } from "./(customer)/providers";
import { Header } from "./components/common/header";
import { NavigationProgress } from "./components/shared/navigation-progress";
import { PwaRegister } from "./components/shared/pwa-register";
import { PwaInstallPrompt } from "./components/shared/pwa-install-prompt";
import "./globals.css";
import "./styles/agriconnect-experience.css";
import "./styles/agriconnect-pages.css";
import "./styles/agriconnect-theme.css";

const inter = Inter({ subsets: ["latin"] });

export const metadata: Metadata = {
  title: "AgriConnect",
  description: "A modern marketplace connecting farmers, buyers, warehouses, and delivery partners.",
  manifest: "/manifest.webmanifest",
  applicationName: "AgriConnect",
  appleWebApp: { capable: true, title: "AgriConnect", statusBarStyle: "default" },
  formatDetection: { telephone: false },
  icons: {
    icon: "/icon.svg",
    shortcut: "/icon.svg",
  },
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" data-scroll-behavior="smooth" suppressHydrationWarning>
      <body className={`${inter.className} min-h-screen bg-slate-50 text-slate-900 antialiased`} suppressHydrationWarning>
        <Providers>
          <PwaRegister />
          <PwaInstallPrompt />
          <NavigationProgress />
          <Header />
          <div className="min-h-screen">{children}</div>
          <Toaster
            position="top-right"
            toastOptions={{
              duration: 4000,
              style: {
                background: "var(--background)",
                color: "var(--foreground)",
                border: "1px solid var(--border)",
              },
            }}
          />
        </Providers>
      </body>
    </html>
  );
}
