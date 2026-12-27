"use client";

import { useSession } from "next-auth/react";
import RoleMessagesPage from "../components/chat/role-messages-page";

export default function MessagesPage() {
  const { data: session, status } = useSession();

  if (status === "loading") {
    return (
      <div className="flex min-h-[60vh] items-center justify-center">
        <div className="h-9 w-9 animate-spin rounded-full border-4 border-emerald-600 border-t-transparent" />
      </div>
    );
  }

  const role = (session?.user as any)?.role || "customer";
  return <RoleMessagesPage role={role} />;
}
