"use client";

import { useState, useEffect, useRef, useMemo } from "react";
import { useSession } from "next-auth/react";
import {
  MessageSquare,
  Send,
  Loader2,
  Users,
  Store,
  Bell,
  Search,
  ArrowLeft,
  ArrowDown,
  Inbox,
  Truck,
  Paperclip,
  MapPin,
  X,
  MoreVertical,
  Trash2,
  Check,
  BellOff,
  ShieldAlert,
  Ban,
  Info,
  ShieldCheck,
  Pin,
  Star,
  Archive,
  ArchiveRestore,
  FileText,
  ExternalLink,
  CheckCircle2,
  CalendarClock,
  AlertCircle,
  Package,
  CalendarDays,
  RotateCcw,
} from "lucide-react";
import { api } from "../../lib/api/client";
import { cn, formatTime, formatDate, formatPrice } from "../../lib/utils";
import { Card, CardContent } from "../ui/card";
import { Button } from "../ui/button";
import { Badge } from "../ui/badge";
import { Input } from "../ui/input";

interface Participant {
  id: string;
  name: string;
  role?: string;
}

interface Conversation {
  id: string;
  conversation_type?: string;
  participants?: Participant[];
  participant?: Participant;
  subject?: string;
  last_message?: { content: string; sender_name: string; sender_role?: string; created_at: string } | null;
  lastMessage?: string;
  unread_count?: number;
  updated_at?: string;
  status?: string;
  order_id?: string;
  order_number?: string;
  linked_issues?: Array<{
    id: string;
    number?: string;
    category?: string;
    status?: string;
    proposed_date?: string;
    proposed_time_slot?: string;
    customer_requested_date?: string;
    resolution_note?: string;
    created_at?: string;
    updated_at?: string;
  }>;
  product_id?: string;
  is_pinned?: boolean;
  is_priority?: boolean;
  is_archived?: boolean;
  is_archived_by_me?: boolean;
  archive_at?: string;
  completed_at?: string;
  retention_days?: number;
  action_required_count?: number;
  urgent_count?: number;
  pinned_message_count?: number;
  needs_attention?: boolean;
}

interface ChatAttachment {
  type?: string;
  url?: string;
  name?: string;
}

interface QuickAction {
  key: string;
  label: string;
  message: string;
  kind?: string;
  share_kind?: string;
}

type ActionResponse = "accepted" | "rejected" | "confirmed" | "problem_reported";

function responseOptionsForAction(action?: string): Array<{ response: ActionResponse; label: string }> {
  switch (String(action || "")) {
    case "confirm_pickup":
      return [
        { response: "confirmed", label: "Confirm pickup" },
        { response: "rejected", label: "Reject pickup" },
        { response: "problem_reported", label: "Report problem" },
      ];
    case "approve_schedule":
      return [
        { response: "accepted", label: "Approve schedule" },
        { response: "rejected", label: "Reject schedule" },
        { response: "problem_reported", label: "Report problem" },
      ];
    case "confirm_received":
      return [
        { response: "confirmed", label: "Confirm received" },
        { response: "problem_reported", label: "Report discrepancy" },
      ];
    case "accept_transfer":
      return [
        { response: "accepted", label: "Accept transfer" },
        { response: "rejected", label: "Reject transfer" },
        { response: "problem_reported", label: "Report problem" },
      ];
    case "reject_transfer":
      return [
        { response: "accepted", label: "Acknowledge transfer" },
        { response: "rejected", label: "Confirm rejection" },
        { response: "problem_reported", label: "Report problem" },
      ];
    case "confirm_quantity":
      return [
        { response: "confirmed", label: "Confirm quantity" },
        { response: "problem_reported", label: "Report discrepancy" },
      ];
    case "accept_offer":
      return [
        { response: "accepted", label: "Accept offer" },
        { response: "rejected", label: "Reject offer" },
        { response: "problem_reported", label: "Ask for changes" },
      ];
    case "accept_order":
      return [
        { response: "accepted", label: "Accept order" },
        { response: "rejected", label: "Reject order" },
        { response: "problem_reported", label: "Report problem" },
      ];
    case "reject_order":
      return [
        { response: "accepted", label: "Acknowledge" },
        { response: "rejected", label: "Confirm rejection" },
        { response: "problem_reported", label: "Request review" },
      ];
    case "offer_submitted":
      return [
        { response: "accepted", label: "Accept offer" },
        { response: "rejected", label: "Reject offer" },
        { response: "problem_reported", label: "Request clarification" },
      ];
    default:
      return [
        { response: "accepted", label: "Accept" },
        { response: "rejected", label: "Reject" },
        { response: "confirmed", label: "Confirm" },
        { response: "problem_reported", label: "Report problem" },
      ];
  }
}

interface ChatLocation {
  kind?: string;
  label?: string;
  latitude?: number;
  longitude?: number;
}

const NON_PRESENCE_PARTICIPANT_IDS = new Set([
  "support",
  "agriconnect-official",
  "agriconnect-operations",
  "agriconnect-system",
]);

function canCheckParticipantPresence(
  participant: Participant | undefined,
  currentUserId: string,
): participant is Participant {
  if (!participant) return false;
  const participantId = String(participant.id || "").trim();
  const participantRole = String(participant.role || "").toLowerCase();
  return Boolean(
    participantId
    && participantId !== currentUserId
    && !NON_PRESENCE_PARTICIPANT_IDS.has(participantId)
    && !["official", "support", "system"].includes(participantRole),
  );
}

interface ChatMsg {
  id: string;
  conversation_id?: string;
  sender_id: string;
  sender_name: string;
  content: string;
  created_at: string;
  message_type?: string;
  action?: string | null;
  attachments?: ChatAttachment[];
  location?: ChatLocation;
  pinned_by?: string[];
  is_pinned_by_me?: boolean;
  priority?: "normal" | "high";
  action_status?: "pending" | "accepted" | "rejected" | "confirmed" | "problem_reported" | null;
  action_response_by?: string;
  action_response_name?: string;
  action_response_at?: string;
  action_response_note?: string | null;
  action_response_label?: string;
  read_at?: string | null;
  delivered_at?: string | null;
  notification?: {
    title?: string;
    category?: string;
    priority?: string;
    actionUrl?: string | null;
    actionLabel?: string;
    resourceId?: string;
    details?: Record<string, any>;
    sourceNotificationId?: string;
    originalCreatedAt?: string;
    wasReadInNotificationCentre?: boolean;
    sourceStatus?: string;
    sourceType?: string;
  };
}

function participantName(conv: Conversation, userId: string): string {
  const direct = conv.participant;
  if (direct?.id && direct.id !== userId && direct.name) return direct.name;
  const other = conv.participants?.find((p) => p.id !== userId);
  if (other?.name) return other.name;
  if (conv.conversation_type === "cooperative" && conv.subject) return conv.subject;
  if (conv.subject && conv.subject !== "Delivery conversation") return conv.subject;
  return "Contact";
}

function participantRole(conv: Conversation, userId: string): string {
  const direct = conv.participant;
  if (direct?.role) return direct.role;
  return conv.participants?.find((p) => p.id !== userId)?.role || "";
}

function roleDisplayName(role?: string): string {
  const value = String(role || "").toLowerCase().replace(/[\s-]+/g, "_");
  const labels: Record<string, string> = {
    customer: "Customer", buyer_customer: "Customer",
    farmer: "Farmer", producer: "Farmer", cooperative: "Farmer",
    warehouse: "Warehouse", warehouse_manager: "Warehouse", warehouse_staff: "Warehouse",
    main_warehouse: "Warehouse", warehouse_admin: "Warehouse",
    local_hub: "Warehouse", hub: "Warehouse", hub_manager: "Warehouse",
    local_hub_manager: "Warehouse", localhub: "Warehouse",
    delivery: "Delivery Partner", delivery_partner: "Delivery Partner",
    delivery_agent: "Delivery Partner", delivery_manager: "Delivery Partner",
    partner: "Delivery Partner", driver: "Delivery Partner", pickup_team: "Delivery Partner",
    business: "Business", buyer: "Business", wholesaler: "Business",
    business_buyer: "Business",
    admin: "Admin", super_admin: "Admin", finance: "Admin",
    finance_admin: "Admin", support: "Admin", operations: "Admin", security: "Admin",
    official: "AgriConnect Official",
  };
  return labels[value] || (value ? value.replace(/_/g, " ").replace(/\\b\\w/g, (letter) => letter.toUpperCase()) : "AgriConnect participant");
}

function conversationContextLabel(conv: Conversation): string {
  const id = String(conv.id || "").toLowerCase();
  const type = String(conv.conversation_type || "").toLowerCase();
  if (id.startsWith("pickup-route-chat-") || type === "pickup_route") return "Farm Collection Trip";
  if (id.startsWith("transfer-chat-") || type === "transfer") return "Warehouse / Hub Transfer";
  if (id.startsWith("facility-chat-") || type === "facility") return "Facility Coordination";
  if (id.startsWith("incoming-stock-chat-") || type === "incoming_stock") return "Incoming Stock";
  if (id.startsWith("delivery-chat-") || type === "delivery" || type === "trip") return "Delivery";
  if (id.startsWith("order-chat-") || type === "order" || conv.order_id) return "Order";
  if (id.startsWith("product-chat-") || type === "product" || conv.product_id) return "Product";
  if (id.startsWith("rfq-chat-") || type === "rfq") return "Business RFQ";
  if (id.startsWith("cooperative-chat-") || type === "cooperative") return "Cooperative";
  if (id.startsWith("support-") || type === "support") return "Support";
  if (id.startsWith("official-") || type === "official") return "Official";
  if (id.startsWith("issue-chat-") || type === "issue") return conv.order_id ? "Order" : "Support";
  return "General";
}

function conversationTitle(conv: Conversation, userId: string): string {
  const category = conversationCategory(conv);
  const subject = String(conv.subject || "").trim();
  const isGenericSubject = !subject || /^(chat|general|delivery conversation)$/i.test(subject);
  const orderNumber = String(conv.order_number || "").trim();

  if (category === "official") return isGenericSubject ? "AgriConnect Official" : subject;
  if (category === "support") return isGenericSubject ? "AgriConnect Support" : subject;
  if (category === "orders") {
    if (!isGenericSubject && /^order\s*#?/i.test(subject)) return subject;
    if (orderNumber) return `Order #${orderNumber}`;
    const ref = String(conv.order_id || "").trim()
      || (String(conv.id || "").match(/(?:order-chat-|order-)([a-z0-9-]+)/i)?.[1] || "");
    return ref ? `Order #${ref}` : (isGenericSubject ? "Order conversation" : subject);
  }
  if (category === "delivery") {
    // Old delivery-chat documents used the generic subject "Delivery conversation".
    // Prefer the real order reference and never expose that implementation label.
    if (orderNumber) return `Delivery Updates · Order #${orderNumber}`;
    return isGenericSubject ? "Delivery Updates" : subject;
  }
  if (category === "farm_collection") return isGenericSubject ? "Farm Collection Trip" : subject;
  if (category === "incoming_stock") return isGenericSubject ? "Incoming Stock" : subject;
  if (category === "transfers") return isGenericSubject ? "Warehouse / Hub Transfer" : subject;
  if (category === "facility") return isGenericSubject ? "Facility Coordination" : subject;
  if (category === "requests") return isGenericSubject ? "Business Request" : subject;
  if (category === "products") return isGenericSubject ? "Product discussion" : subject;
  if (category === "cooperative") return isGenericSubject ? "Farmer Cooperative" : subject;
  if (category === "operations") return isGenericSubject ? "Operations" : subject;
  return isGenericSubject ? participantName(conv, userId) : subject;
}

type ConversationCategory = "all" | "official" | "support" | "orders" | "products" | "cooperative" | "requests" | "incoming_stock" | "transfers" | "facility" | "farm_collection" | "delivery" | "operations" | "archived";
const CONVERSATION_CATEGORIES: { key: ConversationCategory; label: string }[] = [
  { key: "all", label: "All Chats" },
  { key: "official", label: "Official" },
  { key: "support", label: "Support" },
  { key: "orders", label: "Orders" },
  { key: "products", label: "Products" },
  { key: "cooperative", label: "Cooperative" },
  { key: "requests", label: "Business Requests" },
  { key: "incoming_stock", label: "Incoming Stock" },
  { key: "transfers", label: "Transfers" },
  { key: "facility", label: "Facility Coordination" },
  { key: "farm_collection", label: "Farm Collection" },
  { key: "delivery", label: "Delivery" },
  { key: "operations", label: "Operations" },
  { key: "archived", label: "Archived" },
];
function conversationCategory(conv: Conversation): ConversationCategory {
  const type = String(conv.conversation_type || "").toLowerCase();
  const id = String(conv.id || "").toLowerCase();
  if (conv.status === "archived" || conv.is_archived || conv.is_archived_by_me) return "archived";
  if (type === "official" || id.startsWith("official-")) return "official";
  if (type === "support" || id.startsWith("support-")) return "support";
  if (type === "product" || id.startsWith("product-chat-")) return "products";
  if (type === "cooperative" || id.startsWith("cooperative-chat-")) return "cooperative";
  if (type === "b2b" || type === "rfq" || id.startsWith("rfq-chat-")) return "requests";
  if (type === "issue" || id.startsWith("issue-chat-")) return conv.order_id ? "orders" : "support";
  if (type === "incoming_stock" || id.startsWith("incoming-stock-chat-")) return "incoming_stock";
  if (type === "transfer" || id.startsWith("transfer-chat-")) return "transfers";
  if (type === "facility" || id.startsWith("facility-chat-")) return "facility";
  if (type === "pickup_route" || id.startsWith("pickup-route-chat-")) return "farm_collection";
  if (type === "delivery" || type === "trip" || id.startsWith("delivery-chat-")) return "delivery";
  if (type === "customer" || type === "order" || id.startsWith("order-chat-") || conv.order_id) return "orders";
  return "all";
}

const ROLE_CHAT_CATEGORIES: Record<string, ConversationCategory[]> = {
  // These are the only six AgriConnect account roles. Categories describe
  // business conversations, not additional account or login roles.
  customer: ["support", "orders"],
  farmer: ["official", "support", "products", "orders", "cooperative", "farm_collection", "delivery"],
  warehouse: ["official", "support", "facility", "incoming_stock", "transfers", "orders", "delivery", "farm_collection"],
  delivery: ["official", "support", "facility", "incoming_stock", "farm_collection", "delivery", "orders"],
  business: ["official", "support", "requests", "orders"],
  admin: ["official", "support", "orders", "products", "cooperative", "requests", "incoming_stock", "transfers", "facility", "farm_collection", "delivery"],
};

function normalizeRole(role?: string): string {
  const value = String(role || "").toLowerCase().trim().replace(/[\\s-]+/g, "_");
  if (["delivery_partner", "delivery_agent", "delivery_manager", "partner", "driver", "pickup_team", "pickup"].includes(value)) return "delivery";
  if (["hub", "hub_manager", "localhub", "local_hub", "local_hub_manager", "warehouse_manager", "warehouse_admin", "warehouse_staff", "main_warehouse"].includes(value)) return "warehouse";
  if (["finance", "finance_admin", "support", "operations", "security", "super_admin", "agent"].includes(value)) return "admin";
  if (["buyer", "wholesaler", "business_buyer"].includes(value)) return "business";
  if (["cooperative", "producer"].includes(value)) return "farmer";
  return ["customer", "farmer", "warehouse", "delivery", "business", "admin"].includes(value) ? value : "customer";
}

const ROLE_COUNTERPARTS: Record<string, string[]> = {
  customer: ["official", "support", "admin", "farmer", "delivery", "warehouse"],
  farmer: ["official", "support", "admin", "customer", "business", "warehouse", "delivery", "farmer"],
  warehouse: ["official", "support", "admin", "farmer", "customer", "delivery", "warehouse"],
  delivery: ["official", "support", "admin", "warehouse", "customer", "farmer"],
  business: ["official", "support", "admin", "farmer", "warehouse"],
  admin: ["official", "support", "customer", "farmer", "warehouse", "delivery", "business", "admin"],
};

function isConversationForRole(conv: Conversation, role: string, userId: string): boolean {
  const normalized = normalizeRole(role);
  const category = conversationCategory(conv);
  if (category === "archived") {
    // Archive is a view state, not a business category. Re-check the original
    // order/RFQ/facility type against this role's normal permissions.
    return isConversationForRole({
      ...conv,
      status: "active",
      is_archived: false,
      is_archived_by_me: false,
    }, normalized, userId);
  }
  const allowedCategories = ROLE_CHAT_CATEGORIES[normalized] || ROLE_CHAT_CATEGORIES.customer;
  if (category !== "all" && !allowedCategories.includes(category)) return false;

  const otherParticipants = (conv.participants || []).filter((participant) => String(participant.id) !== userId);
  const directParticipant = conv.participant && String(conv.participant.id) !== userId ? [conv.participant] : [];
  const participants = directParticipant.length ? directParticipant : otherParticipants;
  const counterpartRoles = participants.map((participant) => normalizeRole(participant.role || ""));
  const allowedRoles = ROLE_COUNTERPARTS[normalized] || ROLE_COUNTERPARTS.customer;

  // Keep only conversations involving a counterpart this role is allowed to contact.
  // Empty participant metadata is not enough to expose a conversation in the inbox.
  if (counterpartRoles.length === 0) {
    return category === "official" || category === "support";
  }
  return counterpartRoles.some((counterpart) => allowedRoles.includes(counterpart));
}
function lastMessageText(conv: Conversation): string {
  const content = conv.last_message?.content || conv.lastMessage || "No messages yet";
  if (!conv.last_message?.content) return content;
  const senderRole = conv.last_message.sender_role;
  const senderName = conv.last_message.sender_name;
  const prefix = senderRole ? roleDisplayName(senderRole) : senderName;
  return prefix ? `${prefix}: ${content}` : content;
}

function lastMessageTime(conv: Conversation): string {
  return conv.last_message?.created_at || conv.updated_at || "";
}

function initials(name: string): string {
  return name
    .split(/\s+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((w) => w[0]?.toUpperCase())
    .join("") || "?";
}

function formatDay(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  const today = new Date();
  const startOfToday = new Date(today.getFullYear(), today.getMonth(), today.getDate()).getTime();
  const startOfDay = new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
  if (startOfDay === startOfToday) return "Today";
  const yesterday = new Date(today.getFullYear(), today.getMonth(), today.getDate() - 1).getTime();
  if (startOfDay === yesterday) return "Yesterday";
  return d.toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
}

function messageKey(m: ChatMsg, fallback: string): string {
  return (m.id as string) || (m as any)._id || `${m.created_at}-${m.sender_id}-${fallback}`;
}

function mergeMessages(current: ChatMsg[], incoming: ChatMsg[]): ChatMsg[] {
  const merged = new Map<string, ChatMsg>();
  current.forEach((m, idx) => {
    const key = messageKey(m, `${idx}`);
    if (!merged.has(key)) merged.set(key, m);
  });
  incoming.forEach((m, idx) => {
    const key = messageKey(m, `${idx}`);
    if (!merged.has(key)) merged.set(key, m);
  });
  return Array.from(merged.values()).sort(
    (a, b) => new Date(a.created_at).getTime() - new Date(b.created_at).getTime()
  );
}

function timeAgo(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  const diff = Date.now() - d.getTime();
  if (diff < 0) return formatTime(iso);
  const mins = Math.floor(diff / 60000);
  if (mins < 1) return "now";
  if (mins < 60) return `${mins}m`;
  const hours = Math.floor(mins / 60);
  if (hours < 24) return `${hours}h`;
  const days = Math.floor(hours / 24);
  if (days < 7) return `${days}d`;
  return d.toLocaleDateString(undefined, { day: "numeric", month: "short" });
}

function isImageAttachment(m: ChatMsg): boolean {
  const att = m.attachments?.[0];
  if (!att) return false;
  if (att.type === "document") return false;
  if (!att.url) return false;
  return /\.(jpg|jpeg|png|webp|gif)$/i.test(att.url);
}

function isVideoAttachment(m: ChatMsg): boolean {
  const att = m.attachments?.[0];
  return Boolean(att?.url && (att.type === "video" || /\.(mp4|webm|mov)$/i.test(att.url)));
}

function isDocumentAttachment(m: ChatMsg): boolean {
  const att = m.attachments?.[0];
  return Boolean(att?.url && !isImageAttachment(m) && !isVideoAttachment(m));
}

function AuthenticatedChatAttachment({ message }: { message: ChatMsg }) {
  const attachment = message.attachments?.[0];
  const [objectUrl, setObjectUrl] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  const attachmentPath = attachment?.url || "";

  useEffect(() => {
    if (!attachmentPath.startsWith("/chat/messages/attachment/")) {
      setFailed(Boolean(attachmentPath));
      return;
    }
    let cancelled = false;
    let objectUrlToRevoke: string | null = null;
    setFailed(false);
    setObjectUrl(null);
    void api.blob(attachmentPath)
      .then((blob) => {
        if (cancelled) return;
        objectUrlToRevoke = URL.createObjectURL(blob);
        setObjectUrl(objectUrlToRevoke);
      })
      .catch(() => {
        if (!cancelled) setFailed(true);
      });
    return () => {
      cancelled = true;
      if (objectUrlToRevoke) URL.revokeObjectURL(objectUrlToRevoke);
    };
  }, [attachmentPath]);

  if (!attachmentPath) return null;
  if (failed) {
    return (
      <p className="mb-2 rounded-lg border border-amber-200 bg-amber-50 p-3 text-xs text-amber-800">
        Attachment unavailable or your account no longer has access.
      </p>
    );
  }
  if (!objectUrl) {
    return (
      <div className="mb-2 flex items-center gap-2 rounded-lg border border-slate-200 bg-slate-50 p-3 text-xs text-slate-500">
        <Loader2 className="h-4 w-4 animate-spin" /> Loading private attachment…
      </div>
    );
  }

  if (attachment?.type === "image" || isImageAttachment(message)) {
    return (
      <a href={objectUrl} target="_blank" rel="noopener noreferrer" className="mb-2 block overflow-hidden rounded-lg">
        {/* eslint-disable-next-line @next/next/no-img-element */}
        <img src={objectUrl} alt={attachment?.name || message.content || "Chat attachment"} className="max-h-56 w-full object-contain" />
      </a>
    );
  }
  if (attachment?.type === "video" || isVideoAttachment(message)) {
    return <video src={objectUrl} controls preload="metadata" className="mb-2 max-h-56 w-full rounded-lg bg-slate-950" />;
  }
  return (
    <a href={objectUrl} download={attachment?.name || "AgriConnect-attachment"} target="_blank" rel="noopener noreferrer"
      className="mb-2 flex items-center gap-2 rounded-lg border border-slate-200 bg-slate-50 p-3 text-xs font-medium text-slate-700 hover:bg-slate-100">
      <FileText className="h-5 w-5 shrink-0 text-emerald-700" />
      <span className="min-w-0 flex-1 truncate">{attachment?.name || "Download attachment"}</span>
      <ExternalLink className="h-3.5 w-3.5 shrink-0" />
    </a>
  );
}

function mapsLink(location: ChatLocation): string {
  const lat = location.latitude ?? 0;
  const lng = location.longitude ?? 0;
  return `https://www.google.com/maps?q=${lat},${lng}`;
}

export default function RoleMessagesPage({ role = "farmer" }: { role?: string }) {
  const { data: session, status } = useSession();
  const userId = String((session?.user as any)?.id || "");
  const currentRole = normalizeRole((session?.user as any)?.role || role);
  const roleName = roleDisplayName(currentRole);
  const userName = (session?.user as any)?.name || roleName;
  const userRole = (session?.user as any)?.role || role;

  const [conversations, setConversations] = useState<Conversation[]>([]);
  const [inboxRefreshNotice, setInboxRefreshNotice] = useState<string | null>(null);
  const [messages, setMessages] = useState<ChatMsg[]>([]);
  const [messageLoadError, setMessageLoadError] = useState<string | null>(null);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [text, setText] = useState("");
  const [search, setSearch] = useState("");
  const [loading, setLoading] = useState(true);
  const [msgsLoading, setMsgsLoading] = useState(false);
  const [, setConnected] = useState(false);
  const [sending, setSending] = useState(false);
  const [mobileView, setMobileView] = useState<"list" | "chat">("list");
  const [categoryFilter, setCategoryFilter] = useState<ConversationCategory>("all");
  const [inboxFilter, setInboxFilter] = useState<"all" | "unread" | "priority" | "pinned" | "attention" | "urgent" | "pinned_messages">("all");
  const [messageFilter, setMessageFilter] = useState<"all" | "pinned">("all");
  const [quickActions, setQuickActions] = useState<QuickAction[]>([]);
  const [orderIssueDialog, setOrderIssueDialog] = useState<"report" | "reschedule" | null>(null);
  const [orderIssueType, setOrderIssueType] = useState("quality_issue");
  const [orderIssueDescription, setOrderIssueDescription] = useState("");
  const [requestedDeliveryDate, setRequestedDeliveryDate] = useState("");
  const [requestedDeliverySlot, setRequestedDeliverySlot] = useState("");
  const [selectedIssueId, setSelectedIssueId] = useState("");
  const [issueDecisionDialog, setIssueDecisionDialog] = useState<{
    issueId: string;
    decision: "request_another_date" | "cancel_request";
  } | null>(null);
  const [issueDecisionDate, setIssueDecisionDate] = useState("");
  const [issueDecisionNote, setIssueDecisionNote] = useState("");
  const [issueDecisionBusy, setIssueDecisionBusy] = useState(false);
  const [issueDecisionNotice, setIssueDecisionNotice] = useState<string | null>(null);
  const [orderIssueBusy, setOrderIssueBusy] = useState(false);
  const [orderIssueNotice, setOrderIssueNotice] = useState<string | null>(null);
  const [refundDialogOpen, setRefundDialogOpen] = useState(false);
  const [refundReason, setRefundReason] = useState("damaged_product");
  const [refundDescription, setRefundDescription] = useState("");
  const [refundBusy, setRefundBusy] = useState(false);
  const [refundNotice, setRefundNotice] = useState<string | null>(null);
  const [activeOrderDetails, setActiveOrderDetails] = useState<any>(null);
  const [orderDetailsLoading, setOrderDetailsLoading] = useState(false);
  const [quickActionBusy, setQuickActionBusy] = useState<string | null>(null);
  const [preferenceBusy, setPreferenceBusy] = useState(false);
  const [openConversationMenuId, setOpenConversationMenuId] = useState<string | null>(null);
  const [conversationActionBusyId, setConversationActionBusyId] = useState<string | null>(null);
  const [uploading, setUploading] = useState(false);
  const [sharingLocation, setSharingLocation] = useState(false);
  const [safetyOpen, setSafetyOpen] = useState(false);
  const [blocked, setBlocked] = useState(false);
  const [reportReason, setReportReason] = useState("harassment");
  const [reportDetails, setReportDetails] = useState("");
  const [safetyNotice, setSafetyNotice] = useState("");
  const [safetyBusy, setSafetyBusy] = useState(false);
  const [presence, setPresence] = useState<{online:boolean;last_seen?:string|null}>({online:false,last_seen:null});
  const [presenceMap, setPresenceMap] = useState<Record<string, {online:boolean;last_seen?:string|null}>>({});
  const [typing, setTyping] = useState(false);
  const typingTimerRef = useRef<number | undefined>(undefined);

  const fileInputRef = useRef<HTMLInputElement>(null);

  const socketRef = useRef<WebSocket | null>(null);
  const endRef = useRef<HTMLDivElement>(null);
  const listRef = useRef<HTMLDivElement>(null);
  const [nearBottom, setNearBottom] = useState(true);

  useEffect(() => {
    if (status !== "authenticated" || !userId) return;
    let cancelled = false;
    let requestInFlight = false;
    let hasLoadedNonEmptyInbox = false;
    let hasAppliedRequestedConversation = false;
    let pollTimer: number | undefined;

    const scheduleNextRefresh = (delayMs = 60000) => {
      if (cancelled) return;
      window.clearTimeout(pollTimer);
      // After opening a notification, first load its exact order thread, then
      // hydrate the rest of the inbox in the background. Normal refreshes stay
      // slow and single-flight to avoid overlapping expensive inbox requests.
      pollTimer = window.setTimeout(() => {
        if (document.visibilityState === "visible") {
          void load(true);
        } else {
          scheduleNextRefresh(delayMs);
        }
      }, delayMs);
    };

    const load = async (backgroundRefresh = false) => {
      if (cancelled || requestInFlight) return;
      requestInFlight = true;
      window.clearTimeout(pollTimer);

      try {
        const searchParams = new URLSearchParams(window.location.search);
        const requestedOrderReference = String(
          searchParams.get("orderReference") || searchParams.get("order_reference") || ""
        ).trim();

        // The inbox request must always return the complete left-hand list.
        // Resolve a notification's selected order in parallel, then merge that
        // one thread into the current list without replacing other chats.
        if (!backgroundRefresh && requestedOrderReference && !hasAppliedRequestedConversation) {
          void api.get("/chat/conversations", {
            timeoutMs: 15000,
            params: { order_reference: requestedOrderReference },
          }).then((selectedResponse: any) => {
            if (cancelled) return;
            const selectedList = Array.isArray(selectedResponse?.data) ? selectedResponse.data : [];
            const selected = selectedList[0] as Conversation | undefined;
            if (!selected?.id) return;
            setConversations((current) => {
              const exists = current.some((item) => item.id === selected.id);
              return exists ? current : [selected, ...current];
            });
            setActiveId(selected.id);
          }).catch((error: any) => {
            if (!cancelled) {
              setInboxRefreshNotice(error?.message || "The selected order conversation could not be opened.");
            }
          });
        }

        const res: any = await api.get("/chat/conversations", { timeoutMs: 60000 });
        if (cancelled) return;

        const list = Array.isArray(res?.data)
          ? res.data
          : Array.isArray(res?.conversations)
            ? res.conversations
            : Array.isArray(res?.data?.conversations)
              ? res.data.conversations
              : null;

        if (!Array.isArray(list)) {
          throw new Error("The inbox service returned an invalid conversation list.");
        }

        // A background refresh can briefly return an empty list while the
        // API revalidates linked order and participant records. Preserve the
        // already-loaded inbox in that case. A full page load still accepts
        // an authoritative empty result.
        if (backgroundRefresh && list.length === 0 && hasLoadedNonEmptyInbox) {
          setInboxRefreshNotice(
            "The inbox is temporarily unavailable. Your existing conversations remain visible while we retry."
          );
          return;
        }

        setConversations(list);
        setInboxRefreshNotice(null);
        if (list.length > 0) hasLoadedNonEmptyInbox = true;

        // Notification links can open their exact authorized thread once.
        if (!hasAppliedRequestedConversation) {
          hasAppliedRequestedConversation = true;
          const searchParams = new URLSearchParams(window.location.search);
          const rawRequestedId = searchParams.get("conversationId");
          const requestedOrderReference = String(
            searchParams.get("orderReference") || searchParams.get("order_reference") || ""
          ).trim().toLowerCase();
          const requestedId = rawRequestedId?.startsWith("delivery-chat-")
            ? rawRequestedId.replace("delivery-chat-", "order-chat-")
            : rawRequestedId;
          const requestedConversation = requestedId
            ? list.find((item: Conversation) => item.id === requestedId)
            : requestedOrderReference
              ? list.find((item: Conversation) => {
                  const orderNumber = String(item.order_number || "").trim().toLowerCase();
                  const orderId = String(item.order_id || "").trim().toLowerCase();
                  const conversationId = String(item.id || "").toLowerCase();
                  return orderNumber === requestedOrderReference
                    || orderId === requestedOrderReference
                    || conversationId === `order-chat-${requestedOrderReference}`;
                })
              : undefined;
          // Prefer the requested order, but keep every other inbox item.
          setActiveId((prev) => requestedConversation?.id || prev || list[0]?.id || null);
        } else if (list.length > 0) {
          setActiveId((prev) => prev ?? list[0]?.id ?? null);
        }
      } catch (error: any) {
        if (!cancelled) {
          setInboxRefreshNotice(
            hasLoadedNonEmptyInbox
              ? "Could not refresh the inbox. Your existing conversations remain available; retrying automatically."
              : error?.message || "Conversations could not be loaded. Retrying automatically."
          );
        }
      } finally {
        requestInFlight = false;
        if (!cancelled) {
          setLoading(false);
          scheduleNextRefresh(60000);
        }
      }
    };

    const refreshWhenVisible = () => {
      if (document.visibilityState === "visible") void load(true);
    };

    void load();
    window.addEventListener("focus", refreshWhenVisible);
    document.addEventListener("visibilitychange", refreshWhenVisible);

    return () => {
      cancelled = true;
      window.clearTimeout(pollTimer);
      window.removeEventListener("focus", refreshWhenVisible);
      document.removeEventListener("visibilitychange", refreshWhenVisible);
    };
  }, [userId, status]);

  useEffect(() => {
    if (status !== "authenticated" || conversations.length === 0) return;
    let cancelled = false;
    const loadListPresence = async () => {
      const contacts = conversations
        .map((conversation) => (
          conversation.participant
          || conversation.participants?.find((participant) => participant.id !== userId)
        ))
        .filter((participant): participant is Participant => (
          canCheckParticipantPresence(participant, userId)
        ))
        .map((participant) => participant.id);
      const unique = Array.from(new Set(contacts)).slice(0, 50);
      const entries = await Promise.all(unique.map(async (id) => {
        try {
          const res: any = await api.get(`/chat/presence/${id}`);
          return [id, res?.data || { online: false, last_seen: null }] as const;
        } catch {
          return [id, { online: false, last_seen: null }] as const;
        }
      }));
      if (!cancelled) setPresenceMap(Object.fromEntries(entries));
    };
    void loadListPresence();
    const id = window.setInterval(loadListPresence, 30000);
    return () => { cancelled = true; window.clearInterval(id); };
  }, [status, conversations, userId]);


  useEffect(() => {
    if (!activeId) {
      setMessages([]);
      setMessageLoadError(null);
      setMsgsLoading(false);
      return;
    }
    let cancelled = false;
    let presenceId: number | undefined;
    let presenceCleanup: (() => void) | undefined;

    // Clear the previous thread before loading the newly selected one.
    setMessages([]);
    setMessageLoadError(null);
    setMsgsLoading(true);
    setNearBottom(true);

    const otherParticipant =
      active?.participant || active?.participants?.find((participant) => participant.id !== userId);
    const otherId = canCheckParticipantPresence(otherParticipant, userId)
      ? otherParticipant.id
      : null;

    if (otherId) {
      const loadPresence = () => {
        void api.get(`/chat/presence/${otherId}`)
          .then((res: any) => {
            if (!cancelled) setPresence(res?.data || { online: false, last_seen: null });
          })
          .catch(() => {});
      };
      loadPresence();
      presenceId = window.setInterval(loadPresence, 30000);
      presenceCleanup = () => window.clearInterval(presenceId);
    } else {
      setPresence({ online: false, last_seen: null });
    }

    const loadSafety = async () => {
      try {
        const res: any = await api.get(`/chat/conversations/${activeId}/safety`);
        const ids = res?.data?.blocked_user_ids || [];
        setBlocked(ids.length > 0);
      } catch {
        setBlocked(false);
      }
    };
    void loadSafety();

    const loadMessages = async () => {
      try {
        const res: any = await api.get(`/chat/conversations/${activeId}/messages`);
        if (cancelled) return;
        if (!Array.isArray(res?.data)) {
          throw new Error("The Messages service returned an invalid history response.");
        }
        setMessages((current) => {
          const currentThread = current.filter((message) => (
            !message.conversation_id || message.conversation_id === activeId
          ));
          return mergeMessages(currentThread, res.data as ChatMsg[]);
        });
        setMessageLoadError(null);
        setConversations((current) =>
          current.map((c) => (c.id === activeId ? { ...c, unread_count: 0 } : c))
        );
        void api.post(`/chat/conversations/${activeId}/read`).catch(() => {});
      } catch (error: any) {
        if (!cancelled) {
          setMessageLoadError(
            error?.response?.data?.detail
            || error?.message
            || "Messages could not be loaded. The app will retry automatically."
          );
        }
      } finally {
        if (!cancelled) setMsgsLoading(false);
      }
    };

    void loadMessages();
    const pollId = window.setInterval(loadMessages, 4000);

    return () => {
      cancelled = true;
      window.clearInterval(pollId);
      presenceCleanup?.();
    };
  }, [activeId, userId]);
  useEffect(() => {
    if (!activeId) return;
    const host =
      process.env.NEXT_PUBLIC_API_URL
        ? new URL(process.env.NEXT_PUBLIC_API_URL, window.location.origin).origin
        : window.location.origin;
    const wsBase = host.replace(/^http:/, "ws:").replace(/^https:/, "wss:");
    const accessToken = (session?.user as any)?.accessToken || (session as any)?.accessToken || "";
    if (!accessToken) {
      setConnected(false);
      return;
    }
    // Never put bearer credentials in a WebSocket URL; server access logs
    // commonly record the full request target, including query parameters.
    const wsUrl = `${wsBase}/api/v1/chat/ws/${activeId}`;

    let socket: WebSocket | null = null;
    let closedByUs = false;
    let reconnectTimer: number | undefined;

    const patchConversation = (msg: ChatMsg) => {
      setConversations((current) => {
        const updated = current.map((c) =>
          c.id === activeId
            ? {
                ...c,
                last_message: {
                  content: msg.content,
                  sender_name: msg.sender_name,
                  created_at: msg.created_at,
                },
                updated_at: msg.created_at,
                unread_count: 0,
              }
            : c
        );
        return updated.sort(
          (a, b) =>
            new Date(lastMessageTime(b)).getTime() - new Date(lastMessageTime(a)).getTime()
        );
      });
    };

    const connect = () => {
      socket = new WebSocket(wsUrl);
      socketRef.current = socket;
      socket.onopen = () => {
        setConnected(false);
        socket?.send(JSON.stringify({ type: "authenticate", token: accessToken }));
      };
      socket.onclose = () => {
        setConnected(false);
        socketRef.current = null;
        if (!closedByUs && activeId) {
          reconnectTimer = window.setTimeout(connect, 3000);
        }
      };
      socket.onerror = () => setConnected(false);
      socket.onmessage = (event) => {
        try {
          const payload = JSON.parse(event.data);
          if (payload.type === "connected") {
            setConnected(true);
            return;
          }
          if (payload.type === "error") {
            setConnected(false);
            return;
          }
          if (payload.type === "typing") {
            if (payload.data?.user_id !== userId) {
              setTyping(Boolean(payload.data?.typing));
              if (payload.data?.typing) {
                window.clearTimeout(typingTimerRef.current);
                typingTimerRef.current = window.setTimeout(() => setTyping(false), 2500);
              }
            }
            return;
          }
          if (payload.type === "new_message" || payload.type === "message_sent") {
            const msg = payload.data as ChatMsg;
            setTyping(false);
            setMessages((current) => mergeMessages(current, [msg]));
            patchConversation(msg);
          }
        } catch {
          // Ignore malformed frames.
        }
      };
    };

    connect();
    return () => {
      closedByUs = true;
      window.clearTimeout(reconnectTimer);
      socket?.close();
      socketRef.current = null;
    };
  }, [activeId, userId, userName, userRole, session]);

  useEffect(() => {
    if (nearBottom) {
      endRef.current?.scrollIntoView({ behavior: "smooth" });
    }
  }, [messages, activeId, nearBottom]);

  const handleScroll = () => {
    const el = listRef.current;
    if (!el) return;
    const distance = el.scrollHeight - el.scrollTop - el.clientHeight;
    setNearBottom(distance < 140);
  };

  const handleTyping = () => {
    setTyping(true);
    window.clearTimeout(typingTimerRef.current);
    typingTimerRef.current = window.setTimeout(() => setTyping(false), 1200);
    if (socketRef.current?.readyState === WebSocket.OPEN) socketRef.current.send(JSON.stringify({ type: "typing", typing: true }));
  };

  const send = async () => {
    const content = text.trim();
    if (!content || !activeId || sending || blocked) return;
    setText("");
    setSending(true);
    try {
      const res: any = await api.post("/chat/messages", {
        conversation_id: activeId,
        content,
        sender_id: userId,
        sender_name: userName,
        sender_role: userRole,
      });
      if (res?.data) {
        const msg = res.data as ChatMsg;
        setMessages((current) => mergeMessages(current, [msg]));
        setConversations((current) => {
          const updated = current.map((c) =>
            c.id === activeId
              ? {
                  ...c,
                  last_message: {
                    content: msg.content,
                    sender_name: msg.sender_name,
                    created_at: msg.created_at,
                  },
                  updated_at: msg.created_at,
                }
              : c
          );
          return updated.sort(
            (a, b) =>
              new Date(lastMessageTime(b)).getTime() - new Date(lastMessageTime(a)).getTime()
          );
        });
      }
    } catch (error: any) {
      setSafetyNotice(error?.response?.data?.detail || "Message could not be sent. Please keep communication related to AgriConnect activity.");
      setText(content);
    } finally {
      setSending(false);
    }
  };

  const markRead = async (conversationId: string | null = activeId) => {
    if (!conversationId) return;
    try {
      await api.post(`/chat/conversations/${encodeURIComponent(conversationId)}/read`);
    } catch {
      // Non-fatal — unread badge simply stays until next poll.
    }
  };

  const handleAttachments = async (selection: FileList | File[] | undefined) => {
    const files = Array.from(selection || []);
    if (!files.length || !activeId || uploading) return;
    setUploading(true);
    let uploaded = 0;
    const failures: string[] = [];
    try {
      for (const file of files) {
        try {
          const res: any = await api.upload(
            `/chat/messages/attachment?conversation_id=${encodeURIComponent(activeId)}`,
            file,
          );
          if (res?.data) {
            setMessages((current) => mergeMessages(current, [res.data as ChatMsg]));
            uploaded += 1;
          } else {
            failures.push(file.name);
          }
        } catch (error: any) {
          failures.push(file.name);
          const detail = error?.response?.data?.detail;
          if (detail) setSafetyNotice(String(detail));
        }
      }
      if (failures.length) {
        setSafetyNotice(`Uploaded ${uploaded} of ${files.length} files. Failed: ${failures.slice(0, 3).join(", ")}.`);
      } else {
        setSafetyNotice(uploaded ? `Uploaded ${uploaded} attachment(s).` : "No attachment was uploaded.");
      }
    } finally {
      setUploading(false);
      if (fileInputRef.current) fileInputRef.current.value = "";
    }
  };

  const shareLocation = async () => {
    if (!activeId || sharingLocation) return;
    if (!("geolocation" in navigator)) {
      window.alert("Location sharing is not supported on this device.");
      return;
    }
    setSharingLocation(true);
    try {
      const pos = await new Promise<GeolocationPosition>((resolve, reject) =>
        navigator.geolocation.getCurrentPosition(resolve, reject, { timeout: 10000 })
      );
      const { latitude, longitude } = pos.coords;
      const isDelivery = normalizeRole(participantRole(active, userId)) === "delivery";
      const res: any = await api.post("/chat/messages/location", {
        conversation_id: activeId,
        sender_id: userId,
        sender_name: userName,
        sender_role: userRole,
        latitude,
        longitude,
        share_kind: isDelivery ? "delivery" : "pickup",
        label: isDelivery ? "Delivery Meeting Point" : "Farm Pickup Location",
      });
      if (res?.data) {
        const msg = res.data as ChatMsg;
        setMessages((current) => mergeMessages(current, [msg]));
      }
    } catch {
      window.alert("Could not get your location. Please check permissions and try again.");
    } finally {
      setSharingLocation(false);
    }
  };

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase();
    const matching = conversations.filter((c) => {
      if (!isConversationForRole(c, currentRole, userId)) return false;
      const archived = Boolean(c.status === "archived" || c.is_archived || c.is_archived_by_me);
      if (categoryFilter === "archived") {
        if (!archived) return false;
      } else {
        if (archived) return false;
        if (categoryFilter !== "all" && conversationCategory(c) !== categoryFilter) return false;
      }
      if (inboxFilter === "unread" && !(c.unread_count || 0)) return false;
      if (inboxFilter === "priority" && !c.is_priority) return false;
      if (inboxFilter === "pinned" && !c.is_pinned) return false;
      if (inboxFilter === "attention" && !(c.action_required_count || c.unread_count || c.urgent_count)) return false;
      if (inboxFilter === "urgent" && !(c.urgent_count || 0)) return false;
      if (inboxFilter === "pinned_messages" && !(c.pinned_message_count || 0)) return false;
      if (!q) return true;
      return (
        participantName(c, userId).toLowerCase().includes(q) ||
        lastMessageText(c).toLowerCase().includes(q) ||
        (c.subject || "").toLowerCase().includes(q)
      );
    });
    return matching.sort((a, b) => {
      const pinnedDifference = Number(Boolean(b.is_pinned)) - Number(Boolean(a.is_pinned));
      if (pinnedDifference) return pinnedDifference;
      const priorityDifference = Number(Boolean(b.is_priority)) - Number(Boolean(a.is_priority));
      if (priorityDifference) return priorityDifference;
      return new Date(lastMessageTime(b)).getTime() - new Date(lastMessageTime(a)).getTime();
    });
  }, [conversations, search, userId, categoryFilter, currentRole, inboxFilter]);

  useEffect(() => {
    if (categoryFilter === "archived" && inboxFilter !== "all") setInboxFilter("all");
    if (inboxFilter === "unread" && activeId && conversations.some((item) => item.id === activeId)) {
      return;
    }
    if (filtered.length === 0) {
      if (activeId) setActiveId(null);
      return;
    }
    if (!activeId || !filtered.some((item) => item.id === activeId)) {
      setActiveId(filtered[0].id);
    }
  }, [filtered, activeId, inboxFilter, conversations]);

  // Open the exact contextual thread when a notification or issue action links to it.
  // Order notifications may only carry the public order number, so resolve that
  // against the authorized inbox metadata without weakening the chat ACL.
  useEffect(() => {
    if (typeof window === "undefined" || filtered.length === 0) return;
    const params = new URLSearchParams(window.location.search);
    const rawRequestedId = params.get("conversationId") || params.get("conversation_id");
    const requestedId = rawRequestedId?.startsWith("delivery-chat-")
      ? rawRequestedId.replace("delivery-chat-", "order-chat-")
      : rawRequestedId;
    if (requestedId) {
      if (!filtered.some((item) => item.id === requestedId)) return;
      setActiveId(requestedId);
      setMobileView("chat");
      return;
    }

    const orderReference = String(params.get("orderReference") || "").trim().toUpperCase();
    if (!orderReference) return;
    const matchingConversation = filtered.find((item) => {
      const values = [
        item.order_number,
        item.order_id,
        item.subject,
        item.id.startsWith("order-chat-") ? item.id.slice("order-chat-".length) : "",
      ].map((value) => String(value || "").trim().toUpperCase());
      return values.some((value) => value === orderReference || value.includes(orderReference));
    });
    if (matchingConversation) {
      setActiveId(matchingConversation.id);
      setMobileView("chat");
      return;
    }

    // Do not silently open an unrelated first conversation when the order is
    // not in this user's authorized inbox.
    setInboxRefreshNotice(`No conversation for order ${orderReference} is available to this account.`);
  }, [filtered]);

  const active = conversations.find((c) => c.id === activeId);
  const isOrderLinkedConversation = Boolean(
    active?.id.startsWith("order-chat-") || active?.id.startsWith("delivery-chat-")
  );
  const activeOrderId = active?.order_id
    || (active?.id.startsWith("order-chat-")
      ? active.id.slice("order-chat-".length)
      : active?.id.startsWith("delivery-chat-")
        ? active.id.slice("delivery-chat-".length)
        : "");
  // /orders/{id} only exposes full order snapshots to these authorized roles.
  // Other roles still get the conversation and issue actions; show unavailable
  // values rather than interpreting an authorization response as zero totals.
  const canLoadOrderDetails = ["customer", "farmer", "delivery", "admin"].includes(currentRole);

  useEffect(() => {
    if (!isOrderLinkedConversation || !activeOrderId || !canLoadOrderDetails) {
      setActiveOrderDetails(null);
      setOrderDetailsLoading(false);
      return;
    }

    let cancelled = false;
    let inFlight = false;
    const loadOrderDetails = async () => {
      if (inFlight) return;
      inFlight = true;
      setOrderDetailsLoading((current) => current || !activeOrderDetails);
      try {
        const response: any = await api.get(`/orders/${encodeURIComponent(activeOrderId)}`);
        const order = response?.data?.data || response?.data || response;
        if (!cancelled && order && typeof order === "object") setActiveOrderDetails(order);
      } catch {
        if (!cancelled) setActiveOrderDetails(null);
      } finally {
        inFlight = false;
        if (!cancelled) setOrderDetailsLoading(false);
      }
    };

    setActiveOrderDetails(null);
    void loadOrderDetails();
    const refreshId = window.setInterval(() => void loadOrderDetails(), 30000);
    return () => {
      cancelled = true;
      window.clearInterval(refreshId);
    };
  }, [activeOrderId, isOrderLinkedConversation, canLoadOrderDetails]);

  const activeOrderUrl = activeOrderId && isOrderLinkedConversation
    ? currentRole === "customer"
      ? `/orders/${encodeURIComponent(activeOrderId)}`
      : currentRole === "farmer"
        ? `/farmer/orders/${encodeURIComponent(activeOrderId)}`
        : currentRole === "delivery"
          ? `/delivery/route?orderId=${encodeURIComponent(activeOrderId)}`
          : null
    : null;
  const actualRole = String(userRole || "").toLowerCase();
  const canProposeSchedule = (
    ["warehouse", "farmer", "delivery"].includes(currentRole) ||
    ["admin", "super_admin", "operations"].includes(actualRole)
  ) && !["support", "finance", "finance_admin"].includes(actualRole);
  const canRequestReschedule = ["customer", "business"].includes(actualRole) || canProposeSchedule;
  const canDecideIssue = ["customer", "business", "admin", "super_admin", "operations"].includes(actualRole);
  const canReportOrderIssue = [
    "customer", "farmer", "warehouse", "delivery", "business",
    "admin", "super_admin", "operations",
  ].includes(actualRole) || ["customer", "farmer", "warehouse", "delivery", "business"].includes(currentRole);
  const canUseOrderIssueWorkflow = Boolean(
    active &&
    isOrderLinkedConversation &&
    activeOrderId &&
    !active.is_archived &&
    !active.is_archived_by_me &&
    active.status !== "archived"
  );
  const activeLinkedIssues = active?.linked_issues || [];
  const orderDisplayNumber = String(
    activeOrderDetails?.orderNumber || active?.order_number || activeOrderId || ""
  );
  const orderDisplayStatus = activeOrderDetails
    ? String(activeOrderDetails.orderStatus || activeOrderDetails.status || "pending").toLowerCase().replace(/_/g, " ")
    : canLoadOrderDetails ? "Loading order" : "Details unavailable";
  const orderItems = Array.isArray(activeOrderDetails?.items) ? activeOrderDetails.items : [];
  const orderItemCount = orderItems.length;
  const orderTotal = Number(activeOrderDetails?.totalAmount ?? activeOrderDetails?.total ?? 0);
  const orderDeliveryDate = activeOrderDetails?.deliveryDate
    || activeOrderDetails?.requestedDeliveryDate
    || activeOrderDetails?.estimatedDeliveryDate;
  const orderDeliverySlot = activeOrderDetails?.deliveryTimeSlot || activeOrderDetails?.deliverySlot?.timeSlot || "";
  const activeName = active ? participantName(active, userId) : "";
  const activeRole = active ? participantRole(active, userId) : "";
  const activeParticipant = active?.participant || active?.participants?.find((participant) => participant.id !== userId);
  const activePresenceAvailable = canCheckParticipantPresence(activeParticipant, userId);
  const activeParticipantId = activeParticipant?.id || "";
  const archiveDate = active?.archive_at ? new Date(active.archive_at) : null;
  const archiveDaysRemaining = archiveDate && !Number.isNaN(archiveDate.getTime())
    ? Math.max(0, Math.ceil((archiveDate.getTime() - Date.now()) / 86400000))
    : null;
  const visibleMessages = messageFilter === "pinned" ? messages.filter((message) => message.is_pinned_by_me) : messages;


  const submitOrderIssue = async () => {
    if (!activeId || !activeOrderId || !orderIssueDialog || orderIssueBusy) return;

    const description = orderIssueDescription.trim();
    if (description.length < 5) {
      setOrderIssueNotice("Please describe the problem in at least 5 characters.");
      return;
    }
    if (orderIssueDialog === "reschedule" && !requestedDeliveryDate) {
      setOrderIssueNotice("Choose a requested delivery date.");
      return;
    }

    setOrderIssueBusy(true);
    setOrderIssueNotice(null);
    try {
      const isReschedule = orderIssueDialog === "reschedule";
      let issueId = "";
      let issueNumber = "";

      // Staff can propose a new date on an existing open customer request,
      // keeping one issue record and one audit history for the full workflow.
      if (isReschedule && canProposeSchedule && selectedIssueId) {
        issueId = selectedIssueId;
        issueNumber = activeLinkedIssues.find((item) => item.id === selectedIssueId)?.number || "";
        await api.post("/official/issues/" + encodeURIComponent(issueId) + "/proposal", {
          proposed_date: requestedDeliveryDate,
          proposed_time_slot: requestedDeliverySlot || null,
          resolution_note: description,
        });
      } else {
        const issueType = isReschedule ? "delivery_delay" : orderIssueType;
        const created: any = await api.post("/official/issues", {
          order_id: activeOrderId,
          issue_type: issueType,
          description,
          proposed_date: isReschedule ? requestedDeliveryDate : null,
          proposed_time_slot: isReschedule ? (requestedDeliverySlot || null) : null,
        });
        const issue = created?.data?.data || created?.data || created;
        issueId = String(issue?.id || issue?._id || "");
        issueNumber = String(issue?.issue_number || issue?.number || "");
        if (!issueId) {
          throw new Error("The issue was saved, but its reference number was not returned.");
        }

        // Customer requests remain reported until an authorized member of the
        // order team proposes a date. Staff can create and propose in one step.
        if (isReschedule && canProposeSchedule) {
          await api.post("/official/issues/" + encodeURIComponent(issueId) + "/proposal", {
            proposed_date: requestedDeliveryDate,
            proposed_time_slot: requestedDeliverySlot || null,
            resolution_note: description,
          });
        }
      }

      setOrderIssueDialog(null);
      setOrderIssueDescription("");
      setRequestedDeliveryDate("");
      setRequestedDeliverySlot("");
      setSelectedIssueId("");
      setOrderIssueNotice(
        (isReschedule ? "Rescheduling request " : "Issue ") +
        (issueNumber ? issueNumber + " " : "") +
        "was submitted successfully."
      );

      const inboxRefresh: any = await api.get("/chat/conversations", { timeoutMs: 30000 });
      const refreshedInbox = Array.isArray(inboxRefresh?.data)
        ? inboxRefresh.data
        : Array.isArray(inboxRefresh?.conversations)
          ? inboxRefresh.conversations
          : [];
      if (refreshedInbox.length) setConversations(refreshedInbox);

      const messagesRefresh: any = await api.get(
        "/chat/conversations/" + encodeURIComponent(activeId) + "/messages"
      );
      const refreshedMessages = Array.isArray(messagesRefresh?.data)
        ? messagesRefresh.data
        : Array.isArray(messagesRefresh?.messages)
          ? messagesRefresh.messages
          : [];
      setMessages((current) => mergeMessages(current, refreshedMessages as ChatMsg[]));
    } catch (error: any) {
      setOrderIssueNotice(
        error?.response?.data?.detail ||
        error?.message ||
        "The request could not be submitted. Please try again."
      );
    } finally {
      setOrderIssueBusy(false);
    }
  };


  const respondToIssueProposal = async (
    issueId: string,
    decision: "accept" | "request_another_date" | "cancel_request",
  ) => {
    if (!issueId || issueDecisionBusy) return;
    if (decision === "request_another_date" && !issueDecisionDate) {
      setIssueDecisionNotice("Choose the date you would prefer.");
      return;
    }
    setIssueDecisionBusy(true);
    setIssueDecisionNotice(null);
    try {
      await api.post("/official/issues/" + encodeURIComponent(issueId) + "/decision", {
        decision,
        requested_date: decision === "request_another_date" ? issueDecisionDate : null,
        note: issueDecisionNote.trim() || null,
      });
      setIssueDecisionDialog(null);
      setIssueDecisionDate("");
      setIssueDecisionNote("");
      setIssueDecisionNotice(
        decision === "accept"
          ? "The proposed delivery date was accepted and the order schedule was updated."
          : decision === "request_another_date"
            ? "Your preferred date was sent to the order team."
            : "The cancellation request was submitted for review."
      );

      const [inboxRefresh, messagesRefresh]: any[] = await Promise.all([
        api.get("/chat/conversations", { timeoutMs: 30000 }),
        api.get("/chat/conversations/" + encodeURIComponent(activeId || "") + "/messages"),
      ]);
      const refreshedInbox = Array.isArray(inboxRefresh?.data)
        ? inboxRefresh.data
        : Array.isArray(inboxRefresh?.conversations)
          ? inboxRefresh.conversations
          : [];
      if (refreshedInbox.length) setConversations(refreshedInbox);
      const refreshedMessages = Array.isArray(messagesRefresh?.data)
        ? messagesRefresh.data
        : Array.isArray(messagesRefresh?.messages)
          ? messagesRefresh.messages
          : [];
      setMessages((current) => mergeMessages(current, refreshedMessages as ChatMsg[]));
    } catch (error: any) {
      setIssueDecisionNotice(
        error?.response?.data?.detail ||
        error?.message ||
        "The schedule response could not be submitted. Please try again."
      );
    } finally {
      setIssueDecisionBusy(false);
    }
  };

  const submitOrderRefundRequest = async () => {
    if (!activeOrderId || !refundDescription.trim() || refundBusy) return;
    setRefundBusy(true);
    setRefundNotice(null);
    try {
      const refundType = ["damaged_product", "missing_quantity", "wrong_product", "poor_quality", "spoiled_expired"].includes(refundReason)
        ? refundReason
        : "other";
      const response: any = await api.post(
        `/refunds/orders/${encodeURIComponent(activeOrderId)}/refund-request`,
        {
          refundType,
          reason: refundReason,
          resolution: "full_refund",
          description: refundDescription.trim(),
          affectedItems: [],
        }
      );
      const request = response?.data?.data || response?.data || response;
      const reference = request?.refundId || request?.id || request?.requestId;
      setRefundNotice(
        reference
          ? `Return / refund request ${reference} was submitted.`
          : "Your return / refund request was submitted."
      );
      setRefundDialogOpen(false);
      setRefundDescription("");
      setRefundReason("damaged_product");
    } catch (error: any) {
      setRefundNotice(
        error?.response?.data?.detail ||
        error?.message ||
        "The return / refund request could not be submitted. Please try again."
      );
    } finally {
      setRefundBusy(false);
    }
  };

  const updateConversationPreference = async (
    conversationId: string,
    field: "pinned" | "priority" | "archived",
    value: boolean,
  ) => {
    setPreferenceBusy(true);
    try {
      const res: any = await api.post(
        `/chat/conversations/${encodeURIComponent(conversationId)}/preferences`,
        { [field]: value },
      );
      const updated = res?.data || {};
      setConversations((current) => current.map((conversation) => (
        conversation.id !== conversationId ? conversation : {
          ...conversation,
          is_pinned: updated.pinned ?? (field === "pinned" ? value : conversation.is_pinned),
          is_priority: updated.priority ?? (field === "priority" ? value : conversation.is_priority),
          is_archived_by_me: updated.archived ?? (field === "archived" ? value : conversation.is_archived_by_me),
          is_archived: updated.archived
            ? value || conversation.status === "archived"
            : field === "archived" && !value
              ? conversation.status === "archived"
              : conversation.is_archived,
        }
      )));
      setSafetyNotice("");
      if (field === "archived" && value && conversationId === activeId) {
        setCategoryFilter("archived");
        setInboxFilter("all");
        setMobileView("list");
      }
      return true;
    } catch (error: any) {
      setSafetyNotice(error?.response?.data?.detail || "Could not update conversation preferences.");
      return false;
    } finally {
      setPreferenceBusy(false);
    }
  };

  const markConversationReadFromMenu = async (conversationId: string) => {
    setConversationActionBusyId(conversationId);
    try {
      await api.post(`/chat/conversations/${encodeURIComponent(conversationId)}/read`);
      setConversations((current) => current.map((item) => (
        item.id === conversationId ? { ...item, unread_count: 0 } : item
      )));
      setOpenConversationMenuId(null);
    } catch (error: any) {
      setSafetyNotice(error?.response?.data?.detail || "Could not mark this conversation as read.");
    } finally {
      setConversationActionBusyId(null);
    }
  };

  const toggleConversationMute = async (conversationId: string, muted: boolean) => {
    setConversationActionBusyId(conversationId);
    try {
      await api.post(`/chat/conversations/${encodeURIComponent(conversationId)}/mute`, { muted });
      setConversations((current) => current.map((item) => (
        item.id === conversationId ? { ...item, is_muted_by_me: muted } : item
      )));
      setOpenConversationMenuId(null);
    } catch (error: any) {
      setSafetyNotice(error?.response?.data?.detail || "Could not update conversation notifications.");
    } finally {
      setConversationActionBusyId(null);
    }
  };

  const deleteConversationForMe = async (conversationId: string) => {
    const confirmed = window.confirm(
      "Delete this chat from your Messages? It will disappear only from your inbox. Other participants, order records and business audit history will not be deleted."
    );
    if (!confirmed) return;
    setConversationActionBusyId(conversationId);
    try {
      await api.delete(`/chat/conversations/${encodeURIComponent(conversationId)}`);
      setConversations((current) => current.filter((item) => item.id !== conversationId));
      if (activeId === conversationId) {
        setActiveId(null);
        setMessages([]);
        setMobileView("list");
      }
      setOpenConversationMenuId(null);
    } catch (error: any) {
      setSafetyNotice(error?.response?.data?.detail || "Could not delete this chat from your inbox.");
    } finally {
      setConversationActionBusyId(null);
    }
  };

  const pinMessage = async (message: ChatMsg) => {
    if (!message.id) return;
    const pinned = !message.is_pinned_by_me;
    try {
      await api.post(`/chat/messages/${encodeURIComponent(message.id)}/pin`, { pinned });
      setMessages((current) => current.map((item) => item.id !== message.id ? item : {
        ...item,
        is_pinned_by_me: pinned,
        pinned_by: pinned
          ? Array.from(new Set([...(item.pinned_by || []), userId]))
          : (item.pinned_by || []).filter((id) => id !== userId),
      }));
    } catch (error: any) {
      setSafetyNotice(error?.response?.data?.detail || "Could not update message pin.");
    }
  };

  const setMessagePriority = async (message: ChatMsg) => {
    if (!message.id) return;
    const priority = message.priority === "high" ? "normal" : "high";
    try {
      await api.post(`/chat/messages/${encodeURIComponent(message.id)}/priority`, { priority });
      setMessages((current) => current.map((item) => item.id === message.id ? { ...item, priority } : item));
      setSafetyNotice("");
    } catch (error: any) {
      setSafetyNotice(error?.response?.data?.detail || "Could not update message priority.");
    }
  };

  const respondToAction = async (
    message: ChatMsg,
    response: "accepted" | "rejected" | "confirmed" | "problem_reported",
  ) => {
    if (!message.id || !activeId || message.action_status !== "pending" || quickActionBusy) return;
    setQuickActionBusy(`response-${message.id}`);
    try {
      const result: any = await api.post(
        `/chat/messages/${encodeURIComponent(message.id)}/action-response`,
        { response },
      );
      if (result?.data) {
        setMessages((current) => current.map((item) => item.id === message.id ? { ...item, ...result.data } : item));
      }
      const inbox: any = await api.get("/chat/conversations");
      if (Array.isArray(inbox?.data)) setConversations(inbox.data);
      setSafetyNotice("");
    } catch (error: any) {
      setSafetyNotice(error?.response?.data?.detail || "Could not record your response.");
    } finally {
      setQuickActionBusy(null);
    }
  };

  const sendQuickAction = async (action: QuickAction) => {
    if (!activeId || quickActionBusy || blocked || active?.is_archived || active?.is_archived_by_me) return;
    setQuickActionBusy(action.key);
    try {
      const res: any = await api.post("/chat/messages/quick-action", {
        conversation_id: activeId,
        action: action.key,
        sender_id: userId,
        sender_name: userName,
        sender_role: userRole,
      });
      if (res?.data) setMessages((current) => mergeMessages(current, [res.data as ChatMsg]));
      setSafetyNotice("");
    } catch (error: any) {
      setSafetyNotice(error?.response?.data?.detail || "Could not send this quick response.");
    } finally {
      setQuickActionBusy(null);
    }
  };

  const openConversation = (id: string) => {
    setActiveId(id);
    setMobileView("chat");
    void markRead(id);
    setConversations((current) => current.map((conversation) => (
      conversation.id === id ? { ...conversation, unread_count: 0 } : conversation
    )));
  };

  const goBackToList = () => {
    setMobileView("list");
  };

  useEffect(() => {
    if (!activeId || !active) {
      setQuickActions([]);
      return;
    }
    let cancelled = false;
    const type = activeId.startsWith("order-chat-")
      ? "order"
      : String(active.conversation_type || "").toLowerCase() || "delivery";
    void api.get(`/chat/quick-actions?conversation_type=${encodeURIComponent(type)}&conversation_id=${encodeURIComponent(activeId)}`)
      .then((res: any) => {
        if (!cancelled) setQuickActions(Array.isArray(res?.data) ? res.data : []);
      })
      .catch(() => { if (!cancelled) setQuickActions([]); });
    return () => { cancelled = true; };
  }, [activeId, active?.conversation_type]);

  const visibleCategoryKeys = ROLE_CHAT_CATEGORIES[currentRole] || ROLE_CHAT_CATEGORIES.customer;
  const roleCategoryLabels: Partial<Record<ConversationCategory, string>> = {
    ...(currentRole === "customer" ? {
      all: "All Chats", official: "AgriConnect Official", support: "Customer Support",
      orders: "My Orders",
    } : {}),
    ...(currentRole === "farmer" ? {
      all: "All Chats", official: "AgriConnect Official · Payments", support: "Farmer Support",
      cooperative: "Farmer Cooperative", products: "Product Discussions", orders: "Order Chats",
      farm_collection: "Farm Collection", delivery: "Customer Delivery",
    } : {}),
    ...(currentRole === "warehouse" ? {
      all: "All Chats", official: "AgriConnect Official · Finance & Settlements", support: "Warehouse Support",
      facility: "Local Hub Coordination", incoming_stock: "Incoming Stock",
      transfers: "Warehouse Transfers", orders: "Order Operations",
      delivery: "Outgoing Dispatch & Deliveries", farm_collection: "Farm Collection",
    } : {}),
    ...(currentRole === "delivery" ? {
      all: "All Chats", official: "AgriConnect Official · Trip Payments", support: "Delivery Partner Support",
      facility: "Main Warehouse / Assigned Local Hub", incoming_stock: "Assigned Pickup Team & Incoming Stock",
      farm_collection: "Assigned Pickup Trips", delivery: "Assigned Deliveries", orders: "Order Details",
    } : {}),
    ...(currentRole === "business" ? {
      all: "All Chats", official: "AgriConnect Official", support: "Business Support",
      requests: "My Business Requests", orders: "Confirmed Orders",
    } : {}),
    ...(currentRole === "admin" ? {
      all: "All Authorized Chats", official: "AgriConnect Official Management · Payments",
      support: "Customer & Farmer Support Escalations", orders: "Order & Delivery Operations",
      products: "Product & Stock Issues", cooperative: "Cooperative Coordination",
      requests: "Business Requests", incoming_stock: "Incoming Stock",
      transfers: "Warehouse & Hub Transfers", facility: "Warehouse & Local Hub Coordination",
      farm_collection: "Farm Collection Trips", delivery: "Delivery Partner Issues",
    } : {}),
  };
  const visibleCategoryOrder: ConversationCategory[] = currentRole === "customer"
    ? ["all", "orders", "support", "archived"]
    : CONVERSATION_CATEGORIES
        .filter(({ key }) => key === "all" || key === "archived" || visibleCategoryKeys.includes(key))
        .map(({ key }) => key);
  const visibleCategories = visibleCategoryOrder
    .map((key) => CONVERSATION_CATEGORIES.find((item) => item.key === key))
    .filter((item): item is (typeof CONVERSATION_CATEGORIES)[number] => Boolean(item))
    .map((item) => ({ ...item, label: roleCategoryLabels[item.key] || item.label }));
  const categoryFilters = (
    <div className="border-b bg-white">
      <div className="flex flex-wrap gap-1.5 px-3 py-2">
        {visibleCategories.map(({ key, label }) => {
          const count = conversations.filter((item) => {
            if (!isConversationForRole(item, currentRole, userId)) return false;
            const archived = Boolean(item.status === "archived" || item.is_archived || item.is_archived_by_me);
            return key === "all" ? !archived : key === "archived" ? archived : !archived && conversationCategory(item) === key;
          }).length;
          return <button key={key} type="button" onClick={() => { setCategoryFilter(key); setInboxFilter("all"); }} aria-pressed={categoryFilter === key}
            className={cn("rounded-full px-3 py-1.5 text-xs font-medium", categoryFilter === key ? "bg-emerald-700 text-white" : "border border-slate-200 bg-white text-slate-600 hover:bg-slate-50")}>
            {label}<span className={cn("ml-1.5 rounded-full px-1.5 py-0.5 text-[10px]", categoryFilter === key ? "bg-white/20" : "bg-slate-100")}>{count}</span>
          </button>;
        })}
      </div>
      <div className="flex flex-wrap gap-1.5 px-3 pb-2">
        {([
          ["all", "All"],
          ["unread", "Unread"],
          ["attention", "Needs action"],
          ["urgent", "Urgent"],
          ["priority", "Priority"],
          ["pinned", "Pinned chats"],
          ["pinned_messages", "Pinned messages"],
        ] as const).map(([key, label]) => {
          const count = conversations.filter((item) => {
            if (!isConversationForRole(item, currentRole, userId)) return false;
            if (item.status === "archived" || item.is_archived || item.is_archived_by_me) return false;
            if (key === "all") return true;
            if (key === "unread") return Boolean(item.unread_count);
            if (key === "attention") return Boolean(item.action_required_count || item.unread_count || item.urgent_count);
            if (key === "urgent") return Boolean(item.urgent_count);
            if (key === "priority") return Boolean(item.is_priority);
            if (key === "pinned") return Boolean(item.is_pinned);
            return Boolean(item.pinned_message_count);
          }).length;
          return (
            <button key={key} type="button" onClick={() => {
              const nextCategory = categoryFilter === "archived" ? "all" : categoryFilter;
              setInboxFilter(key);
              if (categoryFilter === "archived") setCategoryFilter("all");
              if (key === "unread") {
                const firstUnread = conversations.find((item) => {
                  if (!isConversationForRole(item, currentRole, userId)) return false;
                  const archived = Boolean(item.status === "archived" || item.is_archived || item.is_archived_by_me);
                  return !archived
                    && (nextCategory === "all" || conversationCategory(item) === nextCategory)
                    && Boolean(item.unread_count);
                });
                setActiveId(firstUnread?.id || null);
                if (firstUnread) setMobileView("chat");
              }
            }}
              aria-pressed={inboxFilter === key}
              className={cn("rounded-full px-2.5 py-1 text-[11px] font-medium", inboxFilter === key ? "bg-emerald-700 text-white" : "bg-slate-100 text-slate-600 hover:bg-slate-200")}>
              {label}<span className="ml-1 opacity-75">{count}</span>
            </button>
          );
        })}
      </div>
    </div>
  );



  return (
    <div className="flex h-full min-h-0 w-full min-w-0 flex-col overflow-hidden">
      <div className="flex shrink-0 flex-wrap items-center justify-between gap-3 border-b border-emerald-950/20 bg-emerald-900 px-4 py-2.5 text-white">
        <div className="flex items-center gap-3">
          <span className="flex h-10 w-10 items-center justify-center rounded-full bg-white/15"><ShieldCheck className="h-6 w-6" /></span>
          <div><h1 className="text-lg font-bold">AgriConnect Official</h1><p className="text-xs text-emerald-100">Private order and support messaging</p></div>
        </div>
        <div className="rounded-full bg-white/10 px-3 py-1 text-xs text-emerald-50">{roleName} conversations</div>
      </div>

      <Card className="mt-0 flex min-h-0 flex-1 overflow-hidden rounded-none border-0 shadow-none">
        <CardContent className="!m-0 flex min-h-0 flex-1 w-full !p-0">
          {/* Conversation list */}
          <div
            className={cn(
              "w-full shrink-0 flex-col border-r bg-white sm:flex sm:w-[310px] lg:w-[330px] 2xl:w-[355px]",
              mobileView === "list" ? "flex" : "hidden"
            )}
          >
            <div className="border-b bg-white">
              {categoryFilters}
              {inboxRefreshNotice && (
                <div role="status" className="border-t border-amber-100 bg-amber-50 px-3 py-2 text-[11px] leading-4 text-amber-800">
                  {inboxRefreshNotice}
                </div>
              )}
              <div className="p-3">
              <div className="relative">
                <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-400" />
                <Input
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                  placeholder="Search your conversations…"
                  className="pl-9"
                />
              </div>
              </div>
            </div>
            <div className="flex-1 divide-y overflow-y-auto">
              {loading && (
                <div className="flex items-center justify-center p-8 text-slate-400">
                  <Loader2 className="h-5 w-5 animate-spin" />
                </div>
              )}
              {!loading && filtered.length === 0 && (
                <div className="flex flex-col items-center justify-center gap-2 p-8 text-center">
                  <Inbox className="h-8 w-8 text-slate-300" />
                  <p className="text-sm text-gray-500">
                    {search
                      ? "No conversations match your search."
                      : inboxFilter === "unread"
                        ? "You’re all caught up. There are no unread conversations."
                        : "No conversations yet for your account."}
                  </p>
                  {!search && inboxFilter !== "unread" && (
                    <p className="text-xs text-gray-400">
                      Only conversations linked to your AgriConnect role, assigned work, orders, products, trips or support cases appear here. General person-to-person chats are not available.
                    </p>
                  )}
                </div>
              )}
              {filtered.map((c) => {
                const name = participantName(c, userId);
                const title = conversationTitle(c, userId);
                const role = participantRole(c, userId);
                const roleLabel = roleDisplayName(role);
                const contextLabel = conversationContextLabel(c);
                const unread = c.unread_count || 0;
                return (
                  <div key={c.id} className={cn("group flex items-start gap-1 px-2 py-2", c.id === activeId ? "bg-emerald-50" : "hover:bg-slate-50")}>
                    <button type="button" onClick={() => openConversation(c.id)}
                      className="flex min-w-0 flex-1 items-start gap-3 rounded-lg px-1 py-1.5 text-left">
                      <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full bg-emerald-100 text-sm font-semibold text-emerald-700">
                        {initials(name)}
                      </div>
                      <div className="min-w-0 flex-1">
                        <div className="flex items-center justify-between gap-2">
                          <p className="truncate text-sm font-semibold text-slate-800">{title}</p>
                          {lastMessageTime(c) && <span className="shrink-0 text-[10px] text-gray-400">{timeAgo(lastMessageTime(c))}</span>}
                        </div>
                        <p className="truncate text-xs text-gray-500">{lastMessageText(c)}</p>
                        <div className="mt-1 flex flex-wrap items-center gap-1.5">
                          <span className="rounded-full bg-emerald-50 px-2 py-0.5 text-[10px] font-medium text-emerald-700">{roleLabel}</span>
                          <span className="rounded-full bg-slate-100 px-2 py-0.5 text-[10px] text-slate-500">{contextLabel}</span>
                          {c.is_priority && <span className="text-[10px] font-semibold text-amber-700">Priority</span>}
                          {(c.urgent_count || 0) > 0 && <span className="rounded-full bg-red-50 px-1.5 py-0.5 text-[10px] font-semibold text-red-700">{c.urgent_count} urgent</span>}
                          {(c.action_required_count || 0) > 0 && <span className="rounded-full bg-amber-50 px-1.5 py-0.5 text-[10px] font-semibold text-amber-800">{c.action_required_count} awaiting response</span>}
                          {c.is_archived && <span className="text-[10px] font-semibold text-slate-500">Archived</span>}
                        </div>
                      </div>
                      {unread > 0 && <Badge variant="destructive" className="h-5 min-w-5 shrink-0 px-1.5 text-[10px]">{unread}</Badge>}
                    </button>
                    <div className="relative shrink-0 self-start pt-1">
                      <button
                        type="button"
                        aria-label={`Conversation options for ${title}`}
                        aria-haspopup="menu"
                        aria-expanded={openConversationMenuId === c.id}
                        title="Conversation options"
                        onClick={(event) => {
                          event.stopPropagation();
                          setOpenConversationMenuId((current) => current === c.id ? null : c.id);
                        }}
                        className={cn(
                          "rounded-md p-1.5 text-slate-500 transition hover:bg-slate-200 hover:text-slate-800 focus:outline-none focus:ring-2 focus:ring-emerald-500",
                          openConversationMenuId === c.id || c.id === activeId ? "visible opacity-100" : "opacity-0 group-hover:opacity-100 group-focus-within:opacity-100"
                        )}
                      >
                        <MoreVertical className="h-4 w-4" />
                      </button>
                      {openConversationMenuId === c.id && (
                        <>
                          <button
                            type="button"
                            aria-label="Close conversation options"
                            className="fixed inset-0 z-30 cursor-default"
                            onClick={() => setOpenConversationMenuId(null)}
                          />
                          <div role="menu" className="absolute right-0 top-9 z-40 w-56 overflow-hidden rounded-xl border border-slate-200 bg-white py-1.5 shadow-xl">
                            <button type="button" role="menuitem" disabled={preferenceBusy || conversationActionBusyId === c.id}
                              onClick={() => {
                                void updateConversationPreference(c.id, "pinned", !c.is_pinned);
                                setOpenConversationMenuId(null);
                              }}
                              className="flex w-full items-center gap-3 px-3 py-2.5 text-left text-sm text-slate-700 hover:bg-slate-50 disabled:opacity-50">
                              <Pin className={cn("h-4 w-4", c.is_pinned && "fill-emerald-100 text-emerald-700")} />
                              {c.is_pinned ? "Unpin Conversation" : "Pin Conversation"}
                            </button>
                            <button type="button" role="menuitem" disabled={preferenceBusy || conversationActionBusyId === c.id || c.status === "archived"}
                              onClick={() => {
                                void updateConversationPreference(c.id, "archived", !c.is_archived_by_me);
                                setOpenConversationMenuId(null);
                              }}
                              className="flex w-full items-center gap-3 px-3 py-2.5 text-left text-sm text-slate-700 hover:bg-slate-50 disabled:opacity-50">
                              {c.is_archived_by_me ? <ArchiveRestore className="h-4 w-4" /> : <Archive className="h-4 w-4" />}
                              {c.is_archived_by_me ? "Restore Chat" : "Archive Chat"}
                            </button>
                            <button type="button" role="menuitem" disabled={conversationActionBusyId === c.id || !c.unread_count}
                              onClick={() => void markConversationReadFromMenu(c.id)}
                              className="flex w-full items-center gap-3 px-3 py-2.5 text-left text-sm text-slate-700 hover:bg-slate-50 disabled:opacity-50">
                              <Check className="h-4 w-4" /> Mark as Read
                            </button>
                            <button type="button" role="menuitem" disabled={conversationActionBusyId === c.id}
                              onClick={() => void toggleConversationMute(c.id, !Boolean((c as any).is_muted_by_me))}
                              className="flex w-full items-center gap-3 px-3 py-2.5 text-left text-sm text-slate-700 hover:bg-slate-50 disabled:opacity-50">
                              <BellOff className="h-4 w-4" /> {(c as any).is_muted_by_me ? "Unmute Conversation" : "Mute Conversation"}
                            </button>
                            <div className="my-1 border-t border-slate-100" />
                            <button type="button" role="menuitem" disabled={conversationActionBusyId === c.id}
                              onClick={() => void deleteConversationForMe(c.id)}
                              className="flex w-full items-center gap-3 px-3 py-2.5 text-left text-sm font-semibold text-red-600 hover:bg-red-50 disabled:opacity-50">
                              <Trash2 className="h-4 w-4" /> Delete Chat
                            </button>
                          </div>
                        </>
                      )}
                    </div>
                  </div>
                );
              })}
            </div>
          </div>

          {/* Chat pane */}
          <div
            className={cn(
              "flex min-h-0 min-w-0 flex-1 flex-col bg-[#efeae2]",
              mobileView === "chat" ? "flex" : "hidden sm:flex"
            )}
          >
            {!active ? (
              <div className="flex flex-1 flex-col items-center justify-center gap-3 bg-slate-50/50 p-6 text-center">
                <MessageSquare className="h-10 w-10 text-slate-300" />
                <p className="text-sm text-gray-500">
                  Select a conversation to start chatting, or open the live chat on one of your orders.
                </p>
              </div>
            ) : (
              <>
                <div className="flex min-h-[54px] shrink-0 items-center justify-between border-b bg-white px-3 py-1.5">
                  <div className="flex min-w-0 items-center gap-3">
                    <Button
                      variant="ghost"
                      size="icon"
                      className="sm:hidden"
                      onClick={goBackToList}
                      aria-label="Back to conversations"
                    >
                      <ArrowLeft className="h-5 w-5" />
                    </Button>
                    <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-emerald-100 text-xs font-semibold text-emerald-700">
                      {initials(activeName)}
                    </div>
                    <div className="min-w-0">
                      <p className="truncate text-[13px] font-semibold leading-5 text-slate-800">{conversationTitle(active, userId)}</p>
                      <p className="truncate text-[10px] leading-4 text-slate-500">
                        {activeName} · {roleDisplayName(activeRole)}
                        {typing && activePresenceAvailable ? <span className="ml-2 font-medium text-emerald-700">typing…</span> : null}
                      </p>
                    </div>
                  </div>
                  <div className="flex items-center gap-1">
                    <Button variant="ghost" size="icon" disabled={preferenceBusy || active.status === "archived"}
                      title={active.is_pinned ? "Unpin chat" : "Pin chat"}
                      aria-label={active.is_pinned ? "Unpin chat" : "Pin chat"}
                      onClick={() => void updateConversationPreference(active.id, "pinned", !active.is_pinned)}>
                      <Pin className={cn("h-4 w-4", active.is_pinned && "fill-current text-emerald-700")} />
                    </Button>
                    <Button variant="ghost" size="icon" disabled={preferenceBusy || active.status === "archived"}
                      title={active.is_priority ? "Remove priority" : "Mark priority"}
                      aria-label={active.is_priority ? "Remove priority" : "Mark priority"}
                      onClick={() => void updateConversationPreference(active.id, "priority", !active.is_priority)}>
                      <Star className={cn("h-4 w-4", active.is_priority && "fill-current text-amber-500")} />
                    </Button>
                    <Button variant="ghost" size="icon" disabled={preferenceBusy || active.status === "archived"}
                      title={active.is_archived_by_me ? "Restore chat" : "Archive chat"}
                      aria-label={active.is_archived_by_me ? "Restore chat" : "Archive chat"}
                      onClick={() => void updateConversationPreference(active.id, "archived", !active.is_archived_by_me)}>
                      {active.is_archived_by_me ? <ArchiveRestore className="h-4 w-4" /> : <Archive className="h-4 w-4" />}
                    </Button>
                    <Button variant="ghost" size="icon" aria-label="Chat safety" title="Block or report"
                      onClick={() => setSafetyOpen((v) => !v)}>
                      <ShieldAlert className="h-4 w-4" />
                    </Button>
                  </div>
                </div>
                {safetyOpen && (
                  <div className="border-b bg-amber-50 px-4 py-3 text-xs text-amber-900">
                    <div className="flex items-start justify-between gap-3">
                      <div>
                        <p className="font-semibold">Marketplace chat safety</p>
                        <p className="mt-1">
                          Use this chat only for orders, deliveries, RFQs, cooperative work, or support.
                          Never share passwords, OTPs, or unnecessary personal information.
                        </p>
                      </div>
                      <button onClick={() => setSafetyOpen(false)} aria-label="Close safety panel">
                        <X className="h-4 w-4" />
                      </button>
                    </div>
                    <div className="mt-3 flex flex-wrap gap-2">
                      <Button
                        size="sm"
                        variant="outline"
                        disabled={safetyBusy || !activeParticipantId || blocked}
                        onClick={async () => {
                          if (!activeId || !activeParticipantId) return;
                          setSafetyBusy(true);
                          try {
                            await api.post(`/chat/conversations/${activeId}/block`, {
                              other_user_id: activeParticipantId,
                              reason: "user_requested",
                            });
                            setBlocked(true);
                            setText("");
                          } finally {
                            setSafetyBusy(false);
                          }
                        }}
                      >
                        <Ban className="mr-1 h-3.5 w-3.5" /> Block
                      </Button>
                      <select
                        value={reportReason}
                        onChange={(e) => setReportReason(e.target.value)}
                        className="rounded-md border bg-white px-2 py-1.5"
                        aria-label="Report reason"
                      >
                        <option value="harassment">Harassment</option>
                        <option value="threats">Threats</option>
                        <option value="sexual_harassment">Sexual harassment</option>
                        <option value="spam">Spam</option>
                        <option value="fraud_scam">Fraud / scam</option>
                        <option value="abusive_language">Abusive language</option>
                        <option value="inappropriate_image">Inappropriate image</option>
                        <option value="hate_abusive_content">Hate / abusive content</option>
                        <option value="personal_information">Asking for personal information</option>
                        <option value="other">Other</option>
                      </select>
                      <Button
                        size="sm"
                        variant="outline"
                        disabled={safetyBusy || !activeParticipantId}
                        onClick={async () => {
                          if (!activeId || !activeParticipantId) return;
                          setSafetyBusy(true);
                          try {
                            await api.post(`/chat/conversations/${activeId}/report`, {
                              other_user_id: activeParticipantId,
                              reason: reportReason,
                              details: reportDetails,
                            });
                            setReportDetails("");
                            window.alert("Report submitted to AgriConnect Safety.");
                          } finally {
                            setSafetyBusy(false);
                          }
                        }}
                      >
                        Report
                      </Button>
                    </div>
                    <Input
                      value={reportDetails}
                      onChange={(e) => setReportDetails(e.target.value)}
                      className="mt-2 bg-white"
                      placeholder="Optional details for the safety team"
                    />
                    {blocked && <p className="mt-2 font-medium">Messaging is blocked for this conversation.</p>}
                  </div>
                )}

                {active.is_archived || active.is_archived_by_me ? (
                  <div className="border-b bg-slate-100 px-4 py-2 text-xs text-slate-700">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span>
                        {active.status === "archived"
                          ? "This completed conversation is archived and read-only. Its messages and audit history are retained."
                          : "This conversation is archived in your inbox. Its history is retained."}
                      </span>
                      {active.is_archived_by_me && active.status !== "archived" && (
                        <Button size="sm" variant="outline" disabled={preferenceBusy}
                          onClick={() => void updateConversationPreference(active.id, "archived", false)}>
                          <ArchiveRestore className="mr-1 h-3.5 w-3.5" /> Restore
                        </Button>
                      )}
                    </div>
                  </div>
                ) : (quickActions.length > 0 && !isOrderLinkedConversation) ? (
                  <div className="border-b bg-white px-3 py-2">
                    {quickActions.length > 0 && !isOrderLinkedConversation && (
                      <>
                    <div className="mb-1 flex items-center gap-1 text-[10px] font-semibold uppercase tracking-wide text-slate-400">
                      <CheckCircle2 className="h-3 w-3" /> Suggested chat responses
                    </div>
                    <div className="flex flex-wrap gap-1.5">
                      {quickActions.map((action) => (
                        <Button key={action.key} type="button" size="sm" variant="outline"
                          className="h-7 px-2 text-[11px]"
                          disabled={Boolean(quickActionBusy) || blocked}
                          onClick={() => void sendQuickAction(action)}>
                          {quickActionBusy === action.key
                            ? <Loader2 className="mr-1 h-3 w-3 animate-spin" />
                            : <CheckCircle2 className="mr-1 h-3 w-3" />}
                          {action.label}
                        </Button>
                      ))}
                    </div>
                    <p className="mt-1 text-[10px] text-slate-400">
                      These buttons send a message only. Complete order, pickup, payment or transfer changes in the linked AgriConnect workflow.
                    </p>
                      </>
                    )}
                  </div>
                ) : null}
                {issueDecisionDialog && canUseOrderIssueWorkflow && (
                  <div className="fixed inset-0 z-[1201] flex items-center justify-center bg-slate-950/40 p-4">
                    <div role="dialog" aria-modal="true" aria-labelledby="issue-decision-title"
                      className="w-full max-w-lg rounded-2xl border bg-white p-5 shadow-2xl">
                      <h2 id="issue-decision-title" className="text-base font-bold text-slate-900">
                        {issueDecisionDialog.decision === "request_another_date" ? "Request another delivery date" : "Request order cancellation"}
                      </h2>
                      <p className="mt-1 text-xs text-slate-500">
                        This response will be added to the existing issue record and shown in Order #{active?.order_number || activeOrderId}.
                      </p>
                      {issueDecisionDialog.decision === "request_another_date" && (
                        <label className="mt-4 block text-xs font-semibold text-slate-700">
                          Your preferred delivery date
                          <input type="date" min={new Date(Date.now() + 86400000).toISOString().slice(0, 10)}
                            value={issueDecisionDate} onChange={(event) => setIssueDecisionDate(event.target.value)}
                            className="mt-1.5 h-10 w-full rounded-lg border border-slate-200 bg-white px-3 text-sm font-normal" />
                        </label>
                      )}
                      <label className="mt-4 block text-xs font-semibold text-slate-700">
                        {issueDecisionDialog.decision === "request_another_date" ? "Additional note (optional)" : "Cancellation reason (optional)"}
                        <textarea value={issueDecisionNote} onChange={(event) => setIssueDecisionNote(event.target.value)}
                          rows={3} maxLength={1000}
                          className="mt-1.5 w-full resize-y rounded-lg border border-slate-200 p-3 text-sm font-normal" />
                      </label>
                      {issueDecisionNotice && issueDecisionDialog && (
                        <p className="mt-2 rounded-lg bg-amber-50 px-3 py-2 text-xs text-amber-800" role="alert">{issueDecisionNotice}</p>
                      )}
                      <div className="mt-4 flex justify-end gap-2">
                        <Button type="button" variant="outline" disabled={issueDecisionBusy} onClick={() => setIssueDecisionDialog(null)}>Back</Button>
                        <Button type="button" disabled={issueDecisionBusy || (issueDecisionDialog.decision === "request_another_date" && !issueDecisionDate)}
                          onClick={() => void respondToIssueProposal(issueDecisionDialog.issueId, issueDecisionDialog.decision)}>
                          {issueDecisionBusy && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}
                          Submit response
                        </Button>
                      </div>
                    </div>
                  </div>
                )}
                {refundDialogOpen && canUseOrderIssueWorkflow && currentRole === "customer" && (
                  <div className="fixed inset-0 z-[1202] flex items-center justify-center bg-slate-950/40 p-4">
                    <div role="dialog" aria-modal="true" aria-labelledby="order-refund-title"
                      className="w-full max-w-lg rounded-2xl border bg-white p-5 shadow-2xl">
                      <div className="mb-4 flex items-start justify-between gap-3">
                        <div>
                          <h2 id="order-refund-title" className="text-base font-bold text-slate-900">Return / Refund Request</h2>
                          <p className="mt-1 text-xs text-slate-500">Order #{orderDisplayNumber}. AgriConnect will check the request against its refund policy.</p>
                        </div>
                        <Button type="button" size="icon" variant="ghost" disabled={refundBusy}
                          onClick={() => setRefundDialogOpen(false)} aria-label="Close refund form">
                          <X className="h-4 w-4" />
                        </Button>
                      </div>
                      <label className="block text-xs font-semibold text-slate-700">
                        Reason
                        <select value={refundReason} onChange={(event) => setRefundReason(event.target.value)}
                          className="mt-1.5 h-10 w-full rounded-lg border border-slate-200 bg-white px-3 text-sm font-normal">
                          <option value="damaged_product">Damaged product</option>
                          <option value="missing_quantity">Missing quantity</option>
                          <option value="wrong_product">Wrong product</option>
                          <option value="poor_quality">Poor quality</option>
                          <option value="spoiled_expired">Spoiled / expired</option>
                          <option value="delivery_too_slow">Delivery taking too long</option>
                          <option value="other">Other</option>
                        </select>
                      </label>
                      <label className="mt-3 block text-xs font-semibold text-slate-700">
                        Describe the issue
                        <textarea value={refundDescription} onChange={(event) => setRefundDescription(event.target.value)}
                          rows={4} maxLength={2000}
                          placeholder="Describe the affected product, quantity and what happened…"
                          className="mt-1.5 w-full resize-y rounded-lg border border-slate-200 p-3 text-sm font-normal" />
                      </label>
                      {refundNotice && refundDialogOpen && (
                        <p className="mt-2 rounded-lg bg-amber-50 px-3 py-2 text-xs text-amber-800" role="alert">{refundNotice}</p>
                      )}
                      <div className="mt-4 flex justify-end gap-2">
                        <Button type="button" variant="outline" disabled={refundBusy} onClick={() => setRefundDialogOpen(false)}>Cancel</Button>
                        <Button type="button" disabled={refundBusy || refundDescription.trim().length < 5}
                          onClick={() => void submitOrderRefundRequest()}>
                          {refundBusy && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}
                          Submit Request
                        </Button>
                      </div>
                    </div>
                  </div>
                )}
                {orderIssueDialog && canUseOrderIssueWorkflow && (
                  <div className="fixed inset-0 z-[1200] flex items-center justify-center bg-slate-950/40 p-4">
                    <div role="dialog" aria-modal="true" aria-labelledby="order-issue-title"
                      className="w-full max-w-lg rounded-2xl border bg-white p-5 shadow-2xl">
                      <div className="mb-4 flex items-start justify-between gap-3">
                        <div>
                          <h2 id="order-issue-title" className="text-base font-bold text-slate-900">
                            {orderIssueDialog === "report" ? "Report an order issue" : canProposeSchedule ? "Propose a new delivery date" : "Request delivery rescheduling"}
                          </h2>
                          <p className="mt-1 text-xs text-slate-500">
                            Order #{active?.order_number || activeOrderId}. This will be recorded against the order and communicated in this chat.
                          </p>
                        </div>
                        <Button type="button" size="icon" variant="ghost" disabled={orderIssueBusy}
                          onClick={() => setOrderIssueDialog(null)} aria-label="Close issue form">
                          <X className="h-4 w-4" />
                        </Button>
                      </div>

                      {orderIssueDialog === "report" && (
                        <label className="mb-3 block text-xs font-semibold text-slate-700">
                          Issue type
                          <select value={orderIssueType} onChange={(event) => setOrderIssueType(event.target.value)}
                            className="mt-1.5 h-10 w-full rounded-lg border border-slate-200 bg-white px-3 text-sm font-normal">
                            <option value="warehouse_delay">Warehouse delay</option>
                            <option value="packing_delay">Packing delay</option>
                            <option value="stock_unavailable">Stock unavailable</option>
                            <option value="quality_issue">Product quality issue</option>
                            <option value="route_blocked">Route blocked</option>
                            <option value="vehicle_unavailable">Vehicle unavailable</option>
                            <option value="delivery_delay">Delivery delay</option>
                            <option value="customer_unavailable">Customer unavailable</option>
                            <option value="address_issue">Address issue</option>
                            <option value="payment_issue">Payment issue</option>
                            <option value="other">Other</option>
                          </select>
                        </label>
                      )}

                      {orderIssueDialog === "reschedule" && (
                        <>
                          {canProposeSchedule && activeLinkedIssues.some((issue) => !["resolved", "cancelled"].includes(String(issue.status || "").toLowerCase())) && (
                            <label className="mb-3 block text-xs font-semibold text-slate-700">
                              Update an existing issue (or create a new one)
                              <select value={selectedIssueId} onChange={(event) => setSelectedIssueId(event.target.value)}
                                className="mt-1.5 h-10 w-full rounded-lg border border-slate-200 bg-white px-3 text-sm font-normal">
                                <option value="">Create a new linked issue</option>
                                {activeLinkedIssues
                                  .filter((issue) => !["resolved", "cancelled"].includes(String(issue.status || "").toLowerCase()))
                                  .map((issue) => (
                                    <option key={issue.id} value={issue.id}>
                                      {issue.number || "Issue"} · {String(issue.status || "open").replace(/_/g, " ")}
                                    </option>
                                  ))}
                              </select>
                            </label>
                          )}
                          <div className="mb-3 grid gap-3 sm:grid-cols-2">
                          <label className="block text-xs font-semibold text-slate-700">
                            {canProposeSchedule ? "Proposed delivery date" : "Requested delivery date"}
                            <input type="date" min={new Date(Date.now() + 86400000).toISOString().slice(0, 10)}
                              value={requestedDeliveryDate} onChange={(event) => setRequestedDeliveryDate(event.target.value)}
                              className="mt-1.5 h-10 w-full rounded-lg border border-slate-200 bg-white px-3 text-sm font-normal" />
                          </label>
                          <label className="block text-xs font-semibold text-slate-700">
                            Preferred time slot
                            <input value={requestedDeliverySlot} onChange={(event) => setRequestedDeliverySlot(event.target.value)}
                              placeholder="e.g. 9 AM - 12 PM"
                              className="mt-1.5 h-10 w-full rounded-lg border border-slate-200 bg-white px-3 text-sm font-normal" />
                          </label>
                          </div>
                        </>
                      )}

                      <label className="block text-xs font-semibold text-slate-700">
                        {orderIssueDialog === "report" ? "Describe the issue" : "Reason for changing the delivery"}
                        <textarea value={orderIssueDescription} onChange={(event) => setOrderIssueDescription(event.target.value)}
                          rows={4} maxLength={2000}
                          placeholder={orderIssueDialog === "report" ? "Describe what happened and what help you need..." : "Explain why the delivery date needs to change..."}
                          className="mt-1.5 w-full resize-y rounded-lg border border-slate-200 p-3 text-sm font-normal outline-none focus:border-emerald-500 focus:ring-2 focus:ring-emerald-100" />
                      </label>

                      {orderIssueNotice && orderIssueDialog && (
                        <p className="mt-2 rounded-lg bg-amber-50 px-3 py-2 text-xs text-amber-800" role="alert">{orderIssueNotice}</p>
                      )}

                      <div className="mt-4 flex justify-end gap-2">
                        <Button type="button" variant="outline" disabled={orderIssueBusy} onClick={() => setOrderIssueDialog(null)}>Cancel</Button>
                        <Button type="button" disabled={orderIssueBusy || orderIssueDescription.trim().length < 5 || (orderIssueDialog === "reschedule" && !requestedDeliveryDate)}
                          onClick={() => void submitOrderIssue()}>
                          {orderIssueBusy && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}
                          {orderIssueDialog === "report" ? "Submit issue" : canProposeSchedule ? "Submit proposal" : "Request reschedule"}
                        </Button>
                      </div>
                    </div>
                  </div>
                )}
                <div className="flex items-center gap-2 border-b border-slate-200 bg-white px-4 py-2 text-xs">
                  <span className="font-semibold text-slate-500">Messages</span>
                  <button type="button" onClick={() => setMessageFilter("all")}
                    aria-pressed={messageFilter === "all"}
                    className={cn("rounded-full px-2.5 py-1", messageFilter === "all" ? "bg-emerald-700 text-white" : "bg-slate-100 text-slate-600")}>
                    All ({messages.length})
                  </button>
                  <button type="button" onClick={() => setMessageFilter("pinned")}
                    aria-pressed={messageFilter === "pinned"}
                    className={cn("rounded-full px-2.5 py-1", messageFilter === "pinned" ? "bg-emerald-700 text-white" : "bg-slate-100 text-slate-600")}>
                    Pinned ({messages.filter((message) => message.is_pinned_by_me).length})
                  </button>
                </div>
                <div
                  ref={listRef}
                  onScroll={handleScroll}
                  className="relative min-h-0 flex-1 space-y-2 overflow-y-auto bg-[#efeae2] [background-image:radial-gradient(#d8d2c8_0.65px,transparent_0.65px)] [background-size:18px_18px] p-4"
                >
                  {msgsLoading && (
                    <div className="flex items-center justify-center py-8 text-slate-400">
                      <Loader2 className="h-5 w-5 animate-spin" />
                    </div>
                  )}
                  {!msgsLoading && messages.length === 0 && (
                    <div className="mx-auto flex max-w-xl flex-col items-center gap-2 px-4 pt-12 text-center">
                      {messageLoadError ? (
                        <>
                          <p className="text-sm font-semibold text-amber-800">Conversation history could not be loaded</p>
                          <p className="text-xs leading-5 text-slate-500">{messageLoadError}</p>
                          <p className="text-xs text-slate-500">The Messages panel retries automatically. Please try again in this conversation.</p>
                        </>
                      ) : (
                        <>
                          <p className="text-sm font-semibold text-slate-600">No messages or activity updates yet</p>
                          <p className="text-xs leading-5 text-slate-500">
                            Order, delivery, pickup, transfer and support notifications linked to this conversation appear here in time order.
                          </p>
                        </>
                      )}
                    </div>
                  )}
                  {!msgsLoading && messageFilter === "pinned" && visibleMessages.length === 0 && (
                    <p className="pt-12 text-center text-sm text-gray-400">You have not pinned any messages in this conversation.</p>
                  )}
                  {!msgsLoading &&
                    visibleMessages.map((m, idx) => {
                      const day = formatDay(m.created_at);
                      const prevDay = idx > 0 ? formatDay(messages[idx - 1].created_at) : "";
                      const mine = m.sender_id === userId;
                      const notificationTitle = String(m.notification?.title || "");
                      const scheduleUpdate = m.message_type === "notification_event"
                        && /reschedul|schedule change|delivery date/i.test(`${notificationTitle} ${m.content || ""}`);
                      const confirmedSchedule = scheduleUpdate
                        && /confirm|accepted|approved|resolved/i.test(`${notificationTitle} ${m.notification?.sourceStatus || ""}`);
                      return (
                        <div key={messageKey(m, `${idx}`)}>
                          {day && day !== prevDay && (
                            <div className="my-3 flex justify-center">
                              <span className="rounded-full bg-white px-3 py-0.5 text-[10px] text-gray-400 shadow-sm">
                                {day}
                              </span>
                            </div>
                          )}
                          <div className={cn("flex", mine ? "justify-end" : "justify-start")}>
                            <div
                              className={cn(
                                m.message_type === "notification_event"
                                  ? "max-w-[min(94%,760px)] rounded-2xl px-3 py-2 text-sm leading-relaxed"
                                  : "max-w-[88%] rounded-2xl px-3 py-2 text-sm leading-relaxed",
                                mine
                                  ? "rounded-br-sm bg-emerald-600 text-white"
                                  : "rounded-bl-sm border bg-white text-slate-800 shadow-sm"
                              )}
                            >
                              {!mine && (
                                <p className="mb-1 text-[10px] font-semibold text-emerald-700">
                                  {m.sender_name || activeName}
                                </p>
                              )}
                              {m.is_pinned_by_me && (
                                <div className="mb-1 flex items-center gap-1 text-[10px] font-semibold text-amber-600">
                                  <Pin className="h-3 w-3 fill-current" /> Important message
                                </div>
                              )}
                              {m.message_type === "quick_action" && (
                                <div className="mb-2 rounded-xl border border-blue-100 bg-blue-50/90 p-3 text-slate-800">
                                  <div className="flex flex-wrap items-center gap-2">
                                    <span className="inline-flex items-center gap-1 rounded-full bg-blue-700 px-2 py-0.5 text-[10px] font-semibold text-white">
                                      <CheckCircle2 className="h-3 w-3" /> {String(m.action || "quick response").replace(/_/g, " ")}
                                    </span>
                                    {m.priority === "high" && <span className="rounded-full bg-red-100 px-2 py-0.5 text-[10px] font-semibold text-red-700">Urgent</span>}
                                    {m.action_status === "pending" && <span className="text-[10px] font-semibold text-amber-800">Awaiting response</span>}
                                    {m.action_status && m.action_status !== "pending" && <span className="text-[10px] font-semibold text-emerald-800">{m.action_status.replace(/_/g, " ")}</span>}
                                  </div>
                                  {m.action_status === "pending" && m.sender_id !== userId && (
                                    <div className="mt-2 flex flex-wrap gap-1.5">
                                      {responseOptionsForAction(m.action).map(({ response, label }) => (
                                        <Button key={response} size="sm" variant="outline"
                                          className="h-7 border-blue-200 bg-white px-2 text-[11px]"
                                          disabled={Boolean(quickActionBusy)}
                                          onClick={() => void respondToAction(m, response)}>
                                          {quickActionBusy === `response-${m.id}` ? <Loader2 className="mr-1 h-3 w-3 animate-spin" /> : null}
                                          {label}
                                        </Button>
                                      ))}
                                    </div>
                                  )}
                                  {m.action_response_name && (
                                    <p className="mt-2 text-[10px] text-slate-600">
                                      Response by {m.action_response_name}
                                      {m.action_response_at ? ` · ${formatTime(m.action_response_at)}` : ""}
                                      {m.action_response_note ? ` · ${m.action_response_note}` : ""}
                                    </p>
                                  )}
                                </div>
                              )}
                              {m.message_type === "notification_event" && m.notification && (
                                <div className={cn(
                                  "mb-2 rounded-xl border p-3 text-slate-800",
                                  scheduleUpdate
                                    ? confirmedSchedule
                                      ? "border-emerald-200 bg-emerald-50"
                                      : "border-blue-200 bg-blue-50"
                                    : "border-emerald-100 bg-emerald-50/90"
                                )}>
                                  <div className="mb-1 flex flex-wrap items-center gap-2">
                                    <span className={cn(
                                      "rounded-full px-2 py-0.5 text-[10px] font-semibold text-white",
                                      scheduleUpdate
                                        ? confirmedSchedule ? "bg-emerald-700" : "bg-blue-700"
                                        : "bg-emerald-700"
                                    )}>
                                      {scheduleUpdate ? "Delivery schedule" : String(m.notification.category || "official").replace(/_/g, " ")}
                                    </span>
                                    {m.notification.priority && (
                                      <span className="text-[10px] font-medium uppercase tracking-wide text-slate-500">
                                        {m.notification.priority}
                                      </span>
                                    )}
                                  </div>
                                  <p className="text-sm font-semibold">{m.notification.title || "AgriConnect Update"}</p>
                                  <p className="mt-1 whitespace-pre-line text-sm leading-5 text-slate-700">{m.content}</p>
                                  <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 border-t border-emerald-100 pt-2 text-[10px] text-slate-500">
                                    {m.notification.originalCreatedAt && (
                                      <span>{formatTime(m.notification.originalCreatedAt)}</span>
                                    )}
                                    {m.notification.sourceStatus && (
                                      <span>Status: {m.notification.sourceStatus}</span>
                                    )}
                                  </div>
                                  {m.notification.actionUrl
                                    && !/notification/i.test(String(m.notification.actionLabel || ""))
                                    && !/\/(?:notifications?|notification-center)(?:\/|\?|$)/i.test(String(m.notification.actionUrl))
                                    && (
                                      <a
                                        href={m.notification.actionUrl}
                                        className="mt-2 inline-flex items-center gap-1.5 rounded-md bg-emerald-700 px-2.5 py-1.5 text-xs font-semibold text-white hover:bg-emerald-800"
                                      >
                                        <ExternalLink className="h-3.5 w-3.5" />
                                        {m.notification.actionLabel || "Open linked workflow"}
                                      </a>
                                    )}
                                  {m.notification.details && Object.keys(m.notification.details).length > 0 && (
                                    <dl className="mt-2 grid gap-1.5 border-t border-emerald-100 pt-2">
                                      {Object.entries(m.notification.details).map(([label, value]) => (
                                        <div key={label} className="flex items-start justify-between gap-3 text-xs">
                                          <dt className="shrink-0 text-slate-500">{label}</dt>
                                          <dd className="text-right font-semibold text-slate-800 break-words">{String(value)}</dd>
                                        </div>
                                      ))}
                                    </dl>
                                  )}
                                </div>
                              )}
                              {m.attachments?.length ? <AuthenticatedChatAttachment message={m} /> : null}
                              {m.location && (
                                <a
                                  href={mapsLink(m.location)}
                                  target="_blank"
                                  rel="noopener noreferrer"
                                  className={cn(
                                    "mb-2 flex items-center gap-2 rounded-lg px-3 py-2 text-xs font-medium",
                                    mine
                                      ? "bg-emerald-700/40 text-emerald-50"
                                      : "bg-emerald-50 text-emerald-700"
                                  )}
                                >
                                  <MapPin className="h-4 w-4 shrink-0" />
                                  <span>{m.location.label || "Shared Location"} — tap to open map</span>
                                </a>
                              )}
                              {m.message_type !== "notification_event" && <p className="whitespace-pre-line">{m.content}</p>}
                              <div className="mt-1 flex items-center justify-end gap-2">
                                {m.priority === "high" && <span className={cn("mr-auto text-[10px] font-semibold", mine ? "text-amber-100" : "text-red-700")}>Urgent</span>}
                                <button
                                  type="button"
                                  title={m.priority === "high" ? "Remove urgent priority" : "Mark message urgent"}
                                  aria-label={m.priority === "high" ? "Remove urgent priority" : "Mark message urgent"}
                                  onClick={() => void setMessagePriority(m)}
                                  className={cn("rounded p-0.5 opacity-70 hover:opacity-100", m.priority === "high" ? "text-amber-500" : mine ? "text-emerald-100" : "text-slate-400")}
                                >
                                  <Star className={cn("h-3 w-3", m.priority === "high" && "fill-current")} />
                                </button>
                                <button
                                  type="button"
                                  title={m.is_pinned_by_me ? "Unpin message" : "Pin important message"}
                                  aria-label={m.is_pinned_by_me ? "Unpin message" : "Pin important message"}
                                  onClick={() => void pinMessage(m)}
                                  className={cn(
                                    "rounded p-0.5 opacity-70 hover:opacity-100",
                                    m.is_pinned_by_me ? "text-amber-500" : mine ? "text-emerald-100" : "text-slate-400"
                                  )}
                                >
                                  <Pin className={cn("h-3 w-3", m.is_pinned_by_me && "fill-current")} />
                                </button>
                                {m.created_at && (
                                  <p className={cn("text-right text-[10px]", mine ? "text-emerald-100" : "text-gray-400")}>
                                    <span>{formatTime(m.created_at)}</span>
                                    {mine && (
                                      <span className="ml-1 font-semibold" title={m.read_at ? "Read" : m.delivered_at ? "Delivered" : "Sent"}>
                                        {m.read_at ? "✓✓" : m.delivered_at ? "✓✓" : "✓"}
                                      </span>
                                    )}
                                  </p>
                                )}
                              </div>
                            </div>
                          </div>
                        </div>
                      );
                    })}
                  <div ref={endRef} />
                  {!nearBottom && (
                    <button
                      onClick={() => endRef.current?.scrollIntoView({ behavior: "smooth" })}
                      className="absolute bottom-3 right-3 flex h-8 w-8 items-center justify-center rounded-full border bg-white text-slate-500 shadow-md transition-colors hover:bg-slate-100"
                      aria-label="Scroll to latest message"
                    >
                      <ArrowDown className="h-4 w-4" />
                    </button>
                  )}
                </div>

                <div className="flex items-center gap-2 border-t bg-[#f7f7f7] p-3">
                  <input
                    ref={fileInputRef}
                    type="file"
                    multiple
                    accept="image/*,.pdf,.txt,video/mp4,video/webm,video/quicktime"
                    className="hidden"
                    onChange={(e) => void handleAttachments(e.target.files || undefined)}
                  />
                  <Button
                    variant="ghost"
                    size="icon"
                    disabled={uploading || !activeId || active.status === "archived" || active.is_archived_by_me}
                    onClick={() => fileInputRef.current?.click()}
                    aria-label="Attach photo, document or video"
                    title="Attach a product photo, damaged-item photo, invoice, receipt or delivery video"
                  >
                    {uploading ? (
                      <Loader2 className="h-4 w-4 animate-spin" />
                    ) : (
                      <Paperclip className="h-4 w-4" />
                    )}
                  </Button>
                  <Button
                    variant="ghost"
                    size="icon"
                    disabled={sharingLocation || !activeId || active.status === "archived" || active.is_archived_by_me}
                    onClick={() => void shareLocation()}
                    aria-label="Share pickup location"
                    title="Share farm pickup location"
                  >
                    {sharingLocation ? (
                      <Loader2 className="h-4 w-4 animate-spin" />
                    ) : (
                      <MapPin className="h-4 w-4" />
                    )}
                  </Button>
                  {safetyNotice && <div className="border-t bg-amber-50 px-3 py-2 text-xs text-amber-900">{safetyNotice}</div>}
                  <Input
                    value={text}
                    onChange={(e) => { setText(e.target.value); handleTyping(); }}
                    onKeyDown={(e) => {
                      if (e.key === "Enter") void send();
                    }}
                    placeholder={blocked ? "Messaging blocked" : conversationCategory(active) === "official" ? "Message AgriConnect Official about payments or account matters…" : `Message about this ${conversationContextLabel(active).toLowerCase()}…`}
                    disabled={sending || blocked || active.status === "archived" || active.is_archived_by_me}
                    className="h-10 flex-1"
                  />
                  <Button onClick={() => void send()} disabled={!text.trim() || sending || blocked || active.status === "archived" || active.is_archived_by_me} size="icon">
                    {sending ? (
                      <Loader2 className="h-4 w-4 animate-spin" />
                    ) : (
                      <Send className="h-4 w-4" />
                    )}
                  </Button>
                </div>
              </>
            )}
          </div>

          {/* Order-focused conversation details and quick actions */}
          <aside className="hidden w-[320px] shrink-0 flex-col border-l border-slate-200 bg-white xl:flex 2xl:w-[350px]">
            <div className="shrink-0 border-b px-4 py-3">
              <div className="flex items-center gap-2 font-semibold text-slate-800">
                <Info className="h-4 w-4 text-emerald-700" /> Conversation info
              </div>
              <p className="mt-1 text-[11px] text-slate-500">
                {isOrderLinkedConversation ? "Details about this order conversation" : "Details available to your signed-in account"}
              </p>
            </div>
            {!active ? (
              <div className="flex flex-1 items-center justify-center p-6 text-center text-sm text-slate-400">Select a conversation to view its details.</div>
            ) : (
              <div className="min-h-0 flex-1 space-y-3 overflow-y-auto p-3">
                <div className="flex items-center gap-3 border-b border-slate-100 px-1 pb-3">
                  <div className="flex h-12 w-12 shrink-0 items-center justify-center rounded-full bg-emerald-100 text-lg font-semibold text-emerald-800">
                    {initials(activeName)}
                  </div>
                  <div className="min-w-0">
                    <h2 className="truncate text-sm font-bold text-slate-900">{activeName}</h2>
                    <p className="mt-0.5 text-xs text-slate-500">{roleDisplayName(activeRole)}</p>
                    <p className="mt-1 inline-flex items-center gap-1 text-[11px] text-slate-500">
                      {activePresenceAvailable
                        ? <><span className={cn("h-2 w-2 rounded-full", presence.online ? "bg-emerald-500" : "bg-slate-300")} />{presence.online ? "Online" : presence.last_seen ? `Last seen ${timeAgo(presence.last_seen)} ago` : "Offline"}</>
                        : activeRole === "official" ? "Official business account" : "AgriConnect support channel"}
                    </p>
                  </div>
                </div>



                {isOrderLinkedConversation && (
                  <section>
                    <h3 className="mb-2 flex items-center gap-2 text-xs font-bold text-slate-800">
                      <Package className="h-4 w-4 text-emerald-700" /> This Conversation
                    </h3>
                    <div className="divide-y divide-slate-100 rounded-xl border border-slate-100 bg-white">
                      <div className="flex items-center justify-between gap-2 px-3 py-2.5 text-xs">
                        <span className="flex min-w-0 items-center gap-2 text-slate-600"><Package className="h-3.5 w-3.5 shrink-0" />Order #{orderDisplayNumber}</span>
                        {activeOrderUrl ? <a href={activeOrderUrl} aria-label="Open order details" className="text-emerald-700"><ExternalLink className="h-3.5 w-3.5" /></a> : <span className="text-slate-300">›</span>}
                      </div>
                      <div className="flex items-center justify-between gap-2 px-3 py-2.5 text-xs">
                        <span className="flex items-center gap-2 text-slate-600"><Truck className="h-3.5 w-3.5" />Status</span>
                        <Badge className="border-sky-200 bg-sky-50 text-[10px] text-sky-800">{orderDisplayStatus}</Badge>
                      </div>
                      <div className="flex items-start justify-between gap-2 px-3 py-2.5 text-xs">
                        <span className="flex items-center gap-2 text-slate-600"><CalendarDays className="h-3.5 w-3.5" />Delivery</span>
                        <span className="text-right font-semibold text-slate-800">
                          {orderDeliveryDate ? formatDate(orderDeliveryDate) : "Not scheduled"}
                          {orderDeliverySlot && <span className="block font-normal text-slate-500">{orderDeliverySlot}</span>}
                        </span>
                      </div>
                      <div className="flex items-center justify-between gap-2 px-3 py-2.5 text-xs">
                        <span className="flex items-center gap-2 text-slate-600"><Package className="h-3.5 w-3.5" />Items & total</span>
                        <span className="font-semibold text-slate-800">{activeOrderDetails ? `${orderItemCount} items · ${formatPrice(orderTotal)}` : "Details unavailable"}</span>
                      </div>
                    </div>
                  </section>
                )}

                <section>
                  <h3 className="mb-2 text-xs font-bold text-slate-800">
                    Participants ({(active.participants || (active.participant ? [active.participant] : [])).length})
                  </h3>
                  <div className="space-y-2">
                    {(active.participants || (active.participant ? [active.participant] : [])).map((person) => (
                      <div key={person.id} className="flex items-center gap-2">
                        <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-emerald-50 text-[11px] font-semibold text-emerald-700">{initials(person.name)}</div>
                        <div className="min-w-0 flex-1">
                          <p className="truncate text-xs font-semibold text-slate-800">{person.name}</p>
                          <p className="text-[10px] capitalize text-slate-500">{roleDisplayName(person.role)}</p>
                        </div>
                        {person.id === userId && <Badge className="border-emerald-200 bg-emerald-50 text-[9px] text-emerald-700">You</Badge>}
                      </div>
                    ))}
                    {!active.participants?.length && !active.participant && <p className="text-xs text-slate-500">Participant details are not available.</p>}
                  </div>
                </section>

                {isOrderLinkedConversation && activeLinkedIssues.length > 0 && (
                  <section>
                    <h3 className="mb-2 text-xs font-bold text-slate-800">Issue status</h3>
                    <div className="space-y-2">
                      {activeLinkedIssues.map((issue) => (
                        <div key={issue.id} className="rounded-lg border border-amber-100 bg-amber-50/70 p-2">
                          <div className="flex items-center justify-between gap-2">
                            <span className="text-[11px] font-semibold text-slate-800">{issue.number || "Order issue"}</span>
                            <Badge variant="outline" className="text-[9px]">{String(issue.status || "open").replace(/_/g, " ")}</Badge>
                          </div>
                          <p className="mt-1 text-[10px] text-slate-600">{String(issue.category || "Issue").replace(/_/g, " ")}</p>
                          {issue.proposed_date && <p className="mt-1 text-[10px] font-medium text-emerald-800">Proposed: {issue.proposed_date}{issue.proposed_time_slot ? ` · ${issue.proposed_time_slot}` : ""}</p>}
                          {issue.customer_requested_date && <p className="mt-1 text-[10px] font-medium text-amber-800">Customer requested: {issue.customer_requested_date}</p>}
                        </div>
                      ))}
                    </div>
                  </section>
                )}

                {isOrderLinkedConversation && (
                  <section>
                    <h3 className="mb-2 flex items-center gap-2 text-xs font-bold text-slate-800">
                      <ShieldCheck className="h-4 w-4 text-emerald-700" /> Quick Actions
                    </h3>
                    <div className="grid grid-cols-2 gap-2">
                      {canReportOrderIssue && (
                        <Button type="button" variant="outline"
                          className="h-[64px] flex-col gap-1 rounded-xl border-rose-200 bg-rose-50/70 px-2 text-[11px] font-semibold text-rose-800 hover:bg-rose-100"
                          disabled={Boolean(blocked) || orderIssueBusy}
                          onClick={() => { setOrderIssueDialog("report"); setOrderIssueNotice(null); }}>
                          <AlertCircle className="h-5 w-5" /> Report Issue
                        </Button>
                      )}
                      <Button type="button" variant="outline"
                        className="h-[64px] flex-col gap-1 rounded-xl border-emerald-200 bg-emerald-50/70 px-2 text-[11px] font-semibold text-emerald-800 hover:bg-emerald-100"
                        disabled={Boolean(blocked) || orderIssueBusy || !canRequestReschedule}
                        onClick={() => {
                          setOrderIssueDialog("reschedule");
                          setOrderIssueType("delivery_delay");
                          setSelectedIssueId(canProposeSchedule
                            ? activeLinkedIssues.find((issue) => !["resolved", "cancelled"].includes(String(issue.status || "").toLowerCase()))?.id || ""
                            : "");
                          setOrderIssueNotice(null);
                        }}>
                        <CalendarClock className="h-5 w-5" /> Reschedule
                      </Button>
                      {currentRole === "customer" && (
                        <Button type="button" variant="outline"
                          className="h-[64px] flex-col gap-1 rounded-xl border-slate-200 bg-white px-2 text-[11px] font-semibold text-slate-700 hover:bg-slate-50"
                          disabled={Boolean(blocked) || refundBusy}
                          onClick={() => { setRefundDialogOpen(true); setRefundNotice(null); }}>
                          <RotateCcw className="h-5 w-5" /> Return / Refund
                        </Button>
                      )}
                      <Button type="button" variant="outline"
                        className="h-[64px] flex-col gap-1 rounded-xl border-slate-200 bg-white px-2 text-[11px] font-semibold text-slate-700 hover:bg-slate-50"
                        disabled={Boolean(blocked) || orderIssueBusy}
                        onClick={() => {
                          setOrderIssueDialog("report");
                          setOrderIssueType("other");
                          setOrderIssueDescription("");
                          setOrderIssueNotice(null);
                        }}>
                        <MessageSquare className="h-5 w-5" />
                        Contact Support
                      </Button>
                    </div>
                  </section>
                )}

                {refundNotice && (
                  <p role="status" className="rounded-lg border border-emerald-100 bg-emerald-50 px-3 py-2 text-[10px] font-medium text-emerald-800">{refundNotice}</p>
                )}
                {active.archive_at && active.status !== "archived" && (
                  <p className="rounded-lg bg-amber-50 px-3 py-2 text-[10px] text-amber-800">
                    Scheduled archive: {archiveDate?.toLocaleDateString()}
                    {archiveDaysRemaining !== null ? ` · ${archiveDaysRemaining} day(s) remaining` : ""}
                  </p>
                )}
                {active.status === "archived" && (
                  <p className="rounded-lg bg-slate-50 px-3 py-2 text-[10px] text-slate-600">Archived history is retained for audit and reference.</p>
                )}
                {!isOrderLinkedConversation && (
                  <section className="rounded-xl border border-emerald-100 bg-emerald-50/70 p-3">
                    <div className="flex items-center gap-2 text-sm font-semibold text-emerald-900"><ShieldCheck className="h-4 w-4" /> Account privacy</div>
                    <p className="mt-1 text-xs leading-relaxed text-emerald-800">This conversation is available only when your account is authorized for the underlying AgriConnect transaction.</p>
                  </section>
                )}
              </div>
            )}
          </aside>
        </CardContent>
      </Card>
    </div>
  );
}