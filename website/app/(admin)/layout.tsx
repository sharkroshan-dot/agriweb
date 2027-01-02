"use client";

import { useEffect } from "react";
import { useRouter } from "next/navigation";
import { useSession } from "next-auth/react";
import { AdminSidebar } from "../components/admin/admin-sidebar";
import { RoleMobileNav } from "../components/shared/role-mobile-nav";
import { WorkflowGuide } from "../components/shared/workflow-guide";
import { RolePageFrame } from "../components/shared/role-page-frame";

export default function AdminLayout({ children }: { children: React.ReactNode }) {
  const { data: session, status } = useSession();
  const router = useRouter();
  const roleMismatch = Boolean(session?.user?.role && session.user.role !== "admin");
  const redirectPending = status === "loading" || status === "unauthenticated" || roleMismatch;

  useEffect(() => {
    if (status === "unauthenticated") {
      router.push("/login");
    }
    if (session?.user?.role && session.user.role !== "admin") {
      router.push(`/${session.user.role}/dashboard`);
    }
  }, [status, session, router]);

  if (redirectPending) {
    return (
      <div className="flex min-h-screen items-center justify-center">
        <div className="h-8 w-8 animate-spin rounded-full border-4 border-primary border-t-transparent" />
      </div>
    );
  }

  return (
    <div className="flex min-h-screen flex-col bg-slate-50">
      <RoleMobileNav role="admin" />
      <div className="flex flex-1 overflow-hidden">
        <AdminSidebar />
        <main className="site-main min-w-0 flex-1 overflow-x-hidden overflow-y-auto px-3 py-5 sm:px-5 sm:py-6 lg:px-8">
          <div className="site-content role-workspace role-admin mx-auto w-full max-w-[1440px]"><WorkflowGuide role="admin" compact /><RolePageFrame role="admin">{children}</RolePageFrame></div>
        </main>
      </div>
    </div>
  );
}
