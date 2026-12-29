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
