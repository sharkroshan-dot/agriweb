/* AgriConnect Web Push service worker. Keep notification navigation same-origin. */
self.addEventListener("install", (event) => {
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(self.clients.claim());
});

function safeNotificationUrl(value) {
  try {
    const url = new URL(value || "/messages", self.location.origin);
    if (url.origin !== self.location.origin) return "/messages";
    return url.pathname + url.search + url.hash;
  } catch {
    return "/messages";
  }
}

self.addEventListener("push", (event) => {
  // If a page is visible, its in-app toast and notification bell already
  // provide immediate feedback. Use OS-level push only in the background.
  const foregroundClients = self.clients.matchAll({
    type: "window",
    includeUncontrolled: true,
  });
  let payload = {};
  try {
    payload = event.data ? event.data.json() : {};
  } catch {
    payload = { body: event.data ? event.data.text() : "You have a new AgriConnect update." };
  }
  const data = payload.data && typeof payload.data === "object" ? payload.data : {};
  const title = payload.title || "AgriConnect";
  const orderReference = data.orderNumber || data.order_number || data.orderId || data.order_id;
  const conversationId = data.conversationId || data.conversation_id;
  const fallbackUrl = conversationId
    ? "/messages?conversationId=" + encodeURIComponent(String(conversationId))
    : orderReference
      ? "/messages?orderReference=" + encodeURIComponent(String(orderReference))
      : "/messages";
  const options = {
    body: payload.body || "You have a new update.",
    icon: payload.icon || "/icon.svg",
    badge: payload.badge || "/icon.svg",
    tag: data.notificationId ? "agriconnect-" + data.notificationId : undefined,
    renotify: false,
    data: { url: safeNotificationUrl(data.url || fallbackUrl) },
  };
  event.waitUntil((async () => {
    const clients = await foregroundClients;
    const visible = clients.some((client) => client.visibilityState === "visible");
    if (!visible) {
      await self.registration.showNotification(title, options);
    }
  })());
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const target = safeNotificationUrl(event.notification.data && event.notification.data.url);
  event.waitUntil((async () => {
    const windows = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
    for (const client of windows) {
      if ("focus" in client) {
        await client.focus();
        if ("navigate" in client) await client.navigate(new URL(target, self.location.origin).href);
        return;
      }
    }
    await self.clients.openWindow(target);
  })());
});
