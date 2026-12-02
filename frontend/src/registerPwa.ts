export function registerPwa() {
  if (!import.meta.env.PROD || !("serviceWorker" in navigator)) return;
  window.addEventListener("load", () => {
    void navigator.serviceWorker.register("/sw.js", { updateViaCache: "none" }).then(registration => {
      const notify = () => window.dispatchEvent(new Event("aurelio-update-ready"));
      if (registration.waiting) notify();
      registration.addEventListener("updatefound", () => {
        registration.installing?.addEventListener("statechange", () => {
          if (registration.waiting && navigator.serviceWorker.controller) notify();
        });
      });
    }).catch(() => { /* Installation is optional; the connected app remains usable. */ });
  }, { once: true });
}
