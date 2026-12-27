"use client";

import { useState } from "react";

import { usePathname } from "next/navigation";
import { PrefetchLink as Link } from "../shared/prefetch-link";
import { useSession } from "next-auth/react";
import { useQuery } from "@tanstack/react-query";
import {
  LayoutDashboard,
  Truck,
  MapPinned,
  PackageCheck,
  History,
  CheckCircle,
  Wallet,
  Banknote,
  LifeBuoy,
  Star,
  MessageSquare,
  Route,
  Warehouse,
  ChevronDown,
  ChevronRight,
} from "lucide-react";
import { cn } from "../../lib/utils";
import { Badge } from "../ui/badge";
import { api } from "../../lib/api/client";

export function DeliverySidebar() {
  const pathname = usePathname();
  const [collapsedGroups, setCollapsedGroups] = useState<string[]>([]);
  const { data: session } = useSession();
  const accessToken = (session as any)?.accessToken;
  const deliveryUser = session?.user as any;
  const userName = deliveryUser?.name
    || [deliveryUser?.firstName, deliveryUser?.lastName].filter(Boolean).join(" ")
    || "Delivery Partner";
  const userEmail = deliveryUser?.email || "";

  const { data: stats } = useQuery({
    queryKey: ["deliveryStats"],
    queryFn: () => api.get("/delivery/me/stats"),
    enabled: Boolean(accessToken),
  });

  const { data: today } = useQuery({
    queryKey: ["deliveryToday"],
    queryFn: () => api.get("/delivery/me/today"),
    enabled: Boolean(accessToken),
  });

  const totalDeliveries = stats?.data?.totalDeliveries || 0;
  const averageRating = stats?.data?.averageRating || 0;
  const totalEarnings = stats?.data?.totalEarnings || 0;
  const onTimeRate = stats?.data?.onTimeDelivery;
  const todayCount = today?.data?.count || 0;
  const isAvailable = stats?.data?.isAvailable;

  const navGroups = [
    {
      label: "Overview",
      items: [
        { name: "Dashboard", href: "/delivery/dashboard", icon: LayoutDashboard },
      ],
    },
    {
      label: "Warehouse Pickup",
      items: [
        { name: "Pickup Assignments", href: "/delivery/pickup-team", icon: Warehouse },
        { name: "Pickup Routes", href: "/delivery/pickup-routes", icon: Route },
        { name: "Pickup History", href: "/delivery/pickup-history", icon: History },
        { name: "Trip Settlement", href: "/delivery/trip-settlement", icon: Banknote },
      ],
    },
    {
      label: "Customer Delivery",
      items: [
        { name: "Order Map & My Deliveries", href: "/delivery/orders", icon: Truck, badge: todayCount > 0 ? todayCount : undefined },
        { name: "Order Map", href: "/delivery/order-map", icon: MapPinned },
        { name: "My Deliveries", href: "/delivery/deliveries", icon: PackageCheck },
        { name: "Delivery Routes", href: "/delivery/route", icon: Route },
        { name: "Delivery History", href: "/delivery/history", icon: History },
      ],
    },
    {
      label: "Communication",
      items: [
        { name: "Messages", href: "/delivery/messages", icon: MessageSquare },
      ],
    },
    {
      label: "Performance & Finance",
      items: [
        { name: "My Ratings", href: "/delivery/ratings", icon: Star },
        { name: "Earnings", href: "/delivery/earnings", icon: Wallet },
        { name: "COD Collection", href: "/delivery/settlements", icon: Banknote },
      ],
    },
    {
      label: "Account & Support",
      items: [
        { name: "Support", href: "/delivery/support", icon: LifeBuoy },
      ],
    },
  ];

  return (
    <aside className="role-sidebar hidden w-64 shrink-0 border-r border-slate-200/80 bg-white md:block">
      <div className="sticky top-16 h-[calc(100vh-4rem)] overflow-y-auto p-4 lg:p-5">
        <div className="mb-6 overflow-hidden rounded-2xl border border-emerald-100 bg-emerald-50/70 p-4 shadow-sm">
          <div className="flex min-w-0 items-start gap-3">
            <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full bg-emerald-100">

              <Truck className="h-5 w-5 text-emerald-600" />
            </div>
            <div className="min-w-0 flex-1">
              <p className="truncate text-sm font-semibold text-slate-900" title={userName}>{userName}</p>
              {userEmail && (
                <p className="mt-0.5 break-all text-[11px] leading-4 text-slate-500" title={userEmail}>{userEmail}</p>
              )}
              <p className="mt-1 truncate text-xs text-slate-500">⭐ {averageRating} ({totalDeliveries} deliveries)</p>
            </div>
          </div>
          <div className="mt-3 flex items-center justify-between gap-3 border-t border-emerald-100 pt-3 text-sm">
            <span className="text-slate-500">Total Earnings</span>
            <span className="shrink-0 font-bold text-emerald-700">{new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR" }).format(totalEarnings)}</span>
          </div>
          <div className="mt-3 flex items-center gap-2">
            <Badge variant="success" className="w-full justify-center">
              {isAvailable ? "🟢 Available" : "🔴 Offline"}
            </Badge>
          </div>
        </div>

        <nav className="space-y-4">
          {navGroups.map((group) => {
            const hasActiveItem = group.items.some((item) =>
              pathname === item.href || pathname?.startsWith(item.href + "/")
            );
            const isCollapsed = collapsedGroups.includes(group.label) && !hasActiveItem;
            return (
              <section key={group.label} aria-label={group.label} className="space-y-1">
                <button
                  type="button"
                  aria-expanded={!isCollapsed}
                  onClick={() => setCollapsedGroups((current) => current.includes(group.label) ? current.filter((label) => label !== group.label) : [...current, group.label])}
                  className="group flex w-full items-center justify-between rounded-lg px-3 py-2 text-left transition-colors hover:bg-slate-50"
                >
                  <span className="text-[10px] font-bold uppercase tracking-wider text-slate-400 group-hover:text-slate-600">{group.label}</span>
                  {isCollapsed ? <ChevronRight className="h-3.5 w-3.5 text-slate-400" /> : <ChevronDown className="h-3.5 w-3.5 text-slate-400" />}
                </button>
                {!isCollapsed && (
                  <div className="ml-2 space-y-1 border-l border-slate-200 pl-2">
                {group.items.map((item) => {
                  const isActive = pathname === item.href || pathname.startsWith(item.href + "/");
                  return (
                    <Link
                      key={item.name}
                      href={item.href}
                      aria-current={isActive ? "page" : undefined}
                      className={cn(
                        "flex items-center justify-between rounded-xl px-3 py-2.5 text-sm font-medium transition-colors duration-150",
                        isActive ? "bg-emerald-700 text-white shadow-sm shadow-emerald-900/10" : "text-slate-600 hover:bg-slate-100 hover:text-slate-950"
                      )}
                    >
                      <div className="flex items-center gap-3">
                        <item.icon className="h-5 w-5" />
                        <span>{item.name}</span>
                      </div>
                      {item.badge && (
                        <Badge
                          variant={isActive ? "secondary" : "default"}
                          className="px-2 py-0 text-xs"
                        >
                          {item.badge}
                        </Badge>
                      )}
                    </Link>
                  );
                })}
              </div>
                )}
              </section>
            );
          })}
        </nav>

        {onTimeRate !== undefined && (
          <div className="delivery-sidebar-on-time-card mt-6 rounded-lg bg-muted/50 p-4">
            <div className="flex items-center gap-3">
              <div className="delivery-sidebar-on-time-icon flex h-10 w-10 items-center justify-center rounded-full bg-green-100">
                <CheckCircle className="h-5 w-5 text-green-600" />
              </div>
              <div>
                <p className="delivery-sidebar-on-time-title text-sm font-medium">On Time Rate</p>
                <p className="delivery-sidebar-on-time-value text-lg font-bold text-green-600">{onTimeRate}%</p>
              </div>
            </div>
            <div className="delivery-sidebar-on-time-track mt-3 h-2 w-full rounded-full bg-muted">
              <div className="delivery-sidebar-on-time-fill h-2 rounded-full bg-green-600" style={{ width: `${onTimeRate}%` }} />
            </div>
          </div>
        )}
      </div>
    </aside>
  );
}
