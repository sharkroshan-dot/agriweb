/**
 * Resolve the authorized Messages conversation linked from a chat notification.
 *
 * Chat notifications are persisted in the normal notification centre. Keep
 * navigation to the internal Messages route and pass the conversation ID as
 * data; the Messages API still re-checks membership before showing history.
 */
export function getChatConversationId(notification: any): string | null {
  if (String(notification?.type || "").toLowerCase() !== "chat") return null;

  const data = notification?.data && typeof notification.data === "object"
    ? notification.data
    : {};
  const targetType = String(data.targetType || data.target_type || "").toLowerCase();
  const conversationId =
    data.conversationId
    || data.conversation_id
    || (targetType === "conversation" ? (data.targetId || data.target_id) : null);

  const value = String(conversationId || "").trim();
  return value || null;
}

export function chatConversationUrl(conversationId: string): string {
  return `/messages?conversationId=${encodeURIComponent(conversationId)}`;
}

/**
 * Find an order reference in a workflow notification so Messages can select
 * the matching order thread even when the notification predates chat mirrors.
 */
export function getNotificationOrderReference(notification: any): string | null {
  const data = notification?.data && typeof notification.data === "object"
    ? notification.data
    : {};
  const candidates = [
    data.orderNumber,
    data.order_number,
    notification?.orderNumber,
    data.orderId,
    data.order_id,
    notification?.orderId,
    notification?.message,
    notification?.title,
  ];
  for (const candidate of candidates) {
    const value = String(candidate || "").trim();
    if (!value) continue;
    const orderNumber = value.match(/ORD-[A-Z0-9-]+/i)?.[0];
    if (orderNumber) return orderNumber.toUpperCase();
    if (candidate === data.orderId || candidate === data.order_id || candidate === notification?.orderId) {
      return value;
    }
  }
  return null;
}

export function notificationOrderConversationUrl(orderReference: string): string {
  return `/messages?orderReference=${encodeURIComponent(orderReference)}`;
}
