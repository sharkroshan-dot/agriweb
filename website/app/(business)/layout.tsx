"use client";

import { useEffect } from "react";
import { useRouter } from "next/navigation";
import { useSession } from "next-auth/react";
import { BusinessSidebar } from "../components/business/business-sidebar";
import { RoleMobileNav } from "../components/shared/role-mobile-nav";
import { Footer } from "../components/common/footer";
import { WorkflowGuide } from "../components/shared/workflow-guide";
import { RolePageFrame } from "../components/shared/role-page-frame";
import { AppPresence } from "../components/chat/app-presence";

export default function BusinessLayout({ children }: { children: React.ReactNode }) {
  const { data: session, status } = useSession();
  const router = useRouter();
  const roleMismatch = Boolean(session?.user?.role && session.user.role !== "business");
  const redirectPending = status === "loading" || status === "unauthenticated" || roleMismatch;

  useEffect(() => {
    if (status === "unauthenticated") {
      router.push("/login");
    }
    if ((session?.user as any)?.role && (session?.user as any)?.role !== "business") {
      router.push(`/${(session?.user as any)?.role}/dashboard`);
    }
  }, [status, session, router]);

  if (redirectPending) {
    return (
      <div className="flex min-h-screen items-center justify-center">
        <div className="h-8 w-8 animate-spin rounded-full border-4 border-emerald-600 border-t-transparent" />
      </div>
    );
  }

  return (
    <div className="flex min-h-screen flex-col">
      <AppPresence />
      <RoleMobileNav role="business" />
      <div className="flex flex-1 bg-transparent">
        <BusinessSidebar />
        <main className="site-main min-w-0 flex-1 overflow-x-hidden px-3 py-5 sm:px-5 sm:py-6 lg:px-8">
          <div className="site-content role-workspace role-business mx-auto w-full max-w-[1440px]"><WorkflowGuide role="business" compact /><RolePageFrame role="business">{children}</RolePageFrame></div>
        </main>
      </div>
      <Footer />
    </div>
  );
}