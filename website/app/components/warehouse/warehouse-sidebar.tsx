"use client";

import { usePathname, useSearchParams } from "next/navigation";
import { useState } from "react";
import { useSession } from "next-auth/react";
import { PrefetchLink as Link } from "../shared/prefetch-link";
import {
  LayoutDashboard, Package, PackageCheck, ArrowDown, ArrowUp, Truck, Warehouse,
  Snowflake, ArrowLeftRight, BarChart, CreditCard, AlertTriangle, Gauge,
  ClipboardCheck, MessageSquare, Boxes, Route, Users, Wallet, ChevronDown, ChevronRight,
} from "lucide-react";
import { cn } from "../../lib/utils";
import { Badge } from "../ui/badge";
import { useQuery } from "@tanstack/react-query";
import { api } from "../../lib/api/client";
import { Button } from "../ui/button";

const navSections = [
  {
    title: "Overview",
    items: [
      { name: "Dashboard", href: "/warehouse/dashboard", icon: LayoutDashboard },
      { name: "Messages", href: "/warehouse/messages", icon: MessageSquare },
    ],
  },
  {
    title: "Facility Management",
    items: [
      { name: "Manage Local Hubs", href: "/hub-management", icon: Warehouse },
      { name: "Delivery Partner Management", href: "/warehouse/delivery-partners", icon: Users },
    ],
  },
  {
    title: "Pickup & Receiving",
    items: [
      { name: "Pickup Partners", href: "/pickup-team", icon: Users },
      { name: "Farm Collection", href: "/collections", icon: Truck },
      { name: "Pickup Routes", href: "/pickup-routes", icon: Route },
      { name: "Incoming Stock", href: "/incoming", icon: ArrowDown },
    ],
  },
  {
    title: "B2B Operations",
    items: [
      { name: "B2B Pickup & Fulfillment", href: "/warehouse/b2b-fulfillment", icon: Truck },
      { name: "B2B Fulfillment Workspace", href: "/warehouse/b2b-fulfillment-workspace", icon: PackageCheck },
    ],
  },
  {
    title: "Farmer & Customer Orders",
    items: [
      { name: "Farmer Fulfillment Orders", href: "/warehouse/farmer-fulfillment", icon: Route },
      { name: "Customer Orders", href: "/warehouse/orders", icon: PackageCheck },
      { name: "Quality Inspection", href: "/warehouse/quality-inspection", icon: ClipboardCheck },
      { name: "Packing & Quality Check", href: "/packing", icon: PackageCheck },
    ],
  },
  {
    title: "Fulfillment & Dispatch",
    items: [
      { name: "Fulfillment & Dispatch", href: "/warehouse/fulfillment-dispatch", icon: Truck },
      { name: "Order Consolidation", href: "/warehouse/order-consolidation", icon: Boxes },
      { name: "Multi-Warehouse Consolidation", href: "/warehouse/multi-warehouse-consolidation", icon: Boxes },
      { name: "Outgoing / Dispatch", href: "/outgoing", icon: ArrowUp },
      { name: "Hub Transfers", href: "/transfers", icon: ArrowLeftRight },
    ],
  },
  {
    title: "Storage & Inventory",
    items: [
      { name: "Cold Storage", href: "/cold-storage", icon: Snowflake },
      { name: "Stock", href: "/stock", icon: Package },
    ],
  },
  {
    title: "Finance & Reporting",
    items: [
      { name: "COD Cash Collection", href: "/warehouse/cod-collection", icon: CreditCard },
      { name: "Warehouse Payments", href: "/warehouse/payments", icon: CreditCard },
      { name: "Farm Collection Settlements", href: "/warehouse/delivery-partner-payments", icon: Truck },
      { name: "Delivery Partner Settlements", href: "/warehouse/delivery-partner-settlements", icon: Wallet },
      { name: "Local Hub Finance", href: "/warehouse/local-hub-finance", icon: Wallet },
      { name: "Reports & Analytics", href: "/warehouse/analytics", icon: BarChart },
    ],
  },
  {
    title: "Account & Settings",
    items: [
      { name: "Profile", href: "/warehouse/profile", icon: Users },
      { name: "Settings", href: "/warehouse/settings", icon: Gauge },
      { name: "Workflow Guide", href: "/warehouse/workflow", icon: ClipboardCheck },
    ],
  },
];

export function WarehouseSidebar() {
  const pathname = usePathname();
  const [collapsedSections, setCollapsedSections] = useState<string[]>([]);
  const searchParams = useSearchParams();
  const { data: session } = useSession();
  const isLocalHubManager = (session?.user as any)?.facilityType === "local_hub";
  const visibleSections = isLocalHubManager ? [
    { title: "Overview", items: [
      { name: "Dashboard", href: "/hub-management", icon: LayoutDashboard },
    ] },
    { title: "Hub Operations", items: [
      { name: "Incoming Orders & Receiving", href: "/hub-management?view=incoming", icon: PackageCheck },
      { name: "Delivery Operations", href: "/hub-management?view=delivery", icon: Truck },
    ] },
    { title: "Delivery Network", items: [
      { name: "Delivery Partner Management", href: "/hub-management?view=delivery-partners", icon: Users },
    ] },
    { title: "Finance & Reporting", items: [
      { name: "Cash Collection", href: "/hub-management?view=cash-collection", icon: CreditCard },
      { name: "Partner Settlements", href: "/hub-management?view=partner-settlements", icon: Wallet },
      { name: "Reports", href: "/hub-management?view=reports", icon: BarChart },
    ] },
  ] : navSections;
  const dashboardQuery = useQuery({
    queryKey: ["warehouseSidebarDashboard"],
    queryFn: () => api.get("/warehouse/me/dashboard"),
    staleTime: 30000,
    refetchInterval: 60000,
    retry: 1,
  });
  const dashboard: any = dashboardQuery.data || {};
  const warehouse = dashboard.warehouse || {};
  const stockSummary = dashboard.stockSummary || {};
  const warehouseName = warehouse.name || "Warehouse";
  const capacityNumber = Number(dashboard.capacityUtilization);
  const totalCapacityNumber = Number(warehouse.totalCapacity ?? dashboard.totalCapacity);
  const usedCapacityNumber = Number(warehouse.usedCapacity ?? dashboard.usedCapacity);
  const totalItemsNumber = Number(stockSummary.totalItems);
  const hasCapacityUnits = Number.isFinite(totalCapacityNumber) && totalCapacityNumber > 0 &&
    Number.isFinite(usedCapacityNumber) && usedCapacityNumber >= 0;
  const rawCapacityUsed = hasCapacityUnits
    ? (usedCapacityNumber / totalCapacityNumber) * 100
    : capacityNumber;
  const capacity = Number.isFinite(rawCapacityUsed) ? Math.max(0, Math.min(100, rawCapacityUsed)) : null;
  const capacityLeft = capacity === null ? null : Math.max(0, 100 - capacity);
  const totalCapacity = hasCapacityUnits ? totalCapacityNumber : null;
  const usedCapacity = hasCapacityUnits ? usedCapacityNumber : null;
  const availableCapacity = hasCapacityUnits ? Math.max(0, totalCapacityNumber - usedCapacityNumber) : null;
  const totalItems = Number.isFinite(totalItemsNumber) ? totalItemsNumber : null;
  const capacityTone = capacity === null ? "neutral" : capacity >= 90 ? "critical" : capacity >= 80 ? "warning" : "healthy";

  return (
    <aside className="role-sidebar warehouse-sidebar hidden w-[276px] shrink-0 border-r border-slate-200/80 bg-white md:block">
      <div className="warehouse-sidebar-inner sticky top-16 h-[calc(100vh-4rem)] overflow-y-auto p-4 lg:p-5">
        <div className="warehouse-identity mb-5 overflow-hidden rounded-2xl border border-emerald-100 bg-emerald-50/70 p-4 shadow-sm">
          <div className="flex items-start gap-3">
            <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full bg-emerald-100">
              <Warehouse className="h-5 w-5 text-emerald-600" />
            </div>
            <div className="min-w-0 flex-1">
              <p className="truncate text-sm font-semibold text-slate-900">{dashboardQuery.isLoading ? "Loading warehouse..." : warehouseName}</p>
              <p className="warehouse-identity-capacity-label text-[11px] text-slate-500">{capacity === null ? "Capacity unavailable" : `Capacity: ${capacity}% used`}</p>
            </div>
          </div>
          <div className="mt-3 grid grid-cols-2 gap-2 border-t border-emerald-100 pt-3">
            <div><p className="text-[11px] text-slate-500">Total Items</p><p className="font-bold tabular-nums">{totalItems === null ? "—" : totalItems.toLocaleString()}</p></div>
            <div><p className="text-[11px] text-slate-500">Capacity left</p><p className={cn("font-bold tabular-nums", capacityTone === "critical" ? "text-rose-600" : capacityTone === "warning" ? "text-amber-600" : "text-emerald-700")}>{capacityLeft === null ? "—" : `${Math.round(capacityLeft)}%`}</p></div>
          </div>
        </div>

        <nav aria-label="Warehouse navigation" className="warehouse-nav space-y-5">
          {visibleSections.map((section) => {
            const hasActiveItem = section.items.some((item) => {
              const view = searchParams.get("view");
              const expectedView = item.href.includes("?view=") ? item.href.split("?view=")[1] : null;
              return pathname === item.href.split("?")[0] && (expectedView ? view === expectedView : !view);
            });
            const isCollapsed = collapsedSections.includes(section.title) && !hasActiveItem;
            return (
              <section key={section.title} aria-label={section.title} className="space-y-1">
                <button
                  type="button"
                  aria-expanded={!isCollapsed}
                  onClick={() => setCollapsedSections((current) => current.includes(section.title) ? current.filter((title) => title !== section.title) : [...current, section.title])}
                  className="group flex w-full items-center justify-between rounded-lg px-2 py-2 text-left transition-colors hover:bg-slate-50"
                >
                  <span className="text-[10px] font-bold uppercase tracking-wider text-slate-400 group-hover:text-slate-600">{section.title}</span>
                  {isCollapsed ? <ChevronRight className="h-3.5 w-3.5 text-slate-400" /> : <ChevronDown className="h-3.5 w-3.5 text-slate-400" />}
                </button>
                {!isCollapsed && (
                  <div className="ml-2 space-y-1 border-l border-slate-200 pl-2">
                    {section.items.map((item) => {
                      const view = searchParams.get("view");
                      const expectedView = item.href.includes("?view=") ? item.href.split("?view=")[1] : null;
                      const isActive = pathname === item.href.split("?")[0] && (expectedView ? view === expectedView : !item.href.includes("?view=") || !view);
                      return (
                        <Link
                          key={item.name}
                          href={item.href}
                          aria-current={isActive ? "page" : undefined}
                          className={cn(
                            "warehouse-nav-link flex items-center gap-3 rounded-lg px-3 py-2.5 text-sm font-medium transition-colors duration-150",
                            isActive ? "bg-emerald-700 text-white shadow-sm shadow-emerald-900/10" : "text-slate-600 hover:bg-slate-100 hover:text-slate-950"
                          )}
                        >
                          <item.icon className="h-4.5 w-4.5 shrink-0" />
                          <span>{item.name}</span>
                        </Link>
                      );
                    })}
                  </div>
                )}
              </section>
            );
          })}
        </nav>

        <div className={cn(
          "warehouse-sidebar-capacity mt-4 overflow-hidden rounded-xl border p-3 shadow-sm",
          capacityTone === "critical" ? "border-rose-200 bg-rose-50" :
            capacityTone === "warning" ? "border-amber-200 bg-amber-50" :
              capacityTone === "healthy" ? "border-emerald-200 bg-emerald-50/80" :
                "border-slate-200 bg-slate-50"
        )}>
          <div className="flex items-start gap-2.5">
            <div className={cn(
              "warehouse-sidebar-capacity-icon mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-lg",
              capacityTone === "critical" ? "bg-rose-100 text-rose-700" :
                capacityTone === "warning" ? "bg-amber-100 text-amber-700" :
                  capacityTone === "healthy" ? "bg-emerald-100 text-emerald-700" :
                    "bg-slate-200 text-slate-600"
            )}>
              {capacityTone === "healthy" || capacityTone === "neutral"
                ? <Gauge className="h-4 w-4" />
                : <AlertTriangle className="h-4 w-4" />}
            </div>
            <div className="min-w-0 flex-1">
              <div className="flex items-center justify-between gap-2">
                <p className="warehouse-sidebar-capacity-title text-xs font-semibold text-slate-800">Current status</p>
                <span className={cn(
                  "warehouse-sidebar-capacity-badge rounded-full px-2 py-0.5 text-[10px] font-semibold",
                  capacityTone === "critical" ? "bg-rose-100 text-rose-700" :
                    capacityTone === "warning" ? "bg-amber-100 text-amber-700" :
                      capacityTone === "healthy" ? "bg-emerald-100 text-emerald-700" : "bg-slate-100 text-slate-600"
                )}>
                  {capacityTone === "critical" ? "Almost full" :
                    capacityTone === "warning" ? "Filling up" :
                      capacityTone === "healthy" ? "Healthy" : "Unavailable"}
                </span>
              </div>
              <div className="warehouse-sidebar-capacity-meta mt-2 flex items-center justify-between gap-2 text-[11px] text-slate-600">
                <span>{hasCapacityUnits
                  ? `${usedCapacity?.toLocaleString()} of ${totalCapacity?.toLocaleString()} used`
                  : "Capacity usage"}</span>
                <span className="warehouse-sidebar-capacity-percent font-semibold tabular-nums text-slate-800">{capacity === null ? "—" : `${Math.round(capacity)}%`}</span>
              </div>
              {capacity !== null && (
                <div className={cn(
                  "warehouse-sidebar-capacity-track mt-1.5 h-1.5 overflow-hidden rounded-full",
                  capacityTone === "critical" ? "bg-rose-200" :
                    capacityTone === "warning" ? "bg-amber-200" : "bg-emerald-100"
                )}>
                  <div
                    className={cn(
                      "warehouse-sidebar-capacity-fill h-full rounded-full transition-[width] duration-300",
                      capacityTone === "critical" ? "bg-rose-600" :
                        capacityTone === "warning" ? "bg-amber-500" : "bg-emerald-600"
                    )}
                    style={{ width: `${capacity}%` }}
                  />
                </div>
              )}
            </div>
          </div>
        </div>
      </div>
    </aside>
  );
}
