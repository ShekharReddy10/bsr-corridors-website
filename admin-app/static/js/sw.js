// BSR Admin — alerts only (no offline caching). Pushes arrive even when the app is closed; tapping one opens it.
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (e) => e.waitUntil(self.clients.claim()));
self.addEventListener("push", (e) => {
  let d = {};
  try { d = e.data ? e.data.json() : {}; } catch (_) { d = { title: e.data ? e.data.text() : "BSR Admin" }; }
  e.waitUntil(self.registration.showNotification(d.title || "BSR Admin", {
    body: d.body || "", tag: d.tag, icon: "/static/img/icon-192.png", badge: "/static/img/icon-192.png",
    data: { url: d.url || "/" },
  }));
});
self.addEventListener("notificationclick", (e) => {
  e.notification.close();
  const url = (e.notification.data && e.notification.data.url) || "/";
  e.waitUntil(self.clients.matchAll({ type: "window", includeUncontrolled: true }).then((list) => {
    const open = list.find((c) => "focus" in c);
    if (open) { return open.focus().then((c) => (c && "navigate" in c ? c.navigate(url) : self.clients.openWindow(url))); }
    return self.clients.openWindow(url);
  }));
});
