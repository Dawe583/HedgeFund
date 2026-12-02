import { useEffect, useState } from "react";

interface InstallPrompt extends Event { prompt(): Promise<void>; userChoice: Promise<{ outcome: "accepted" | "dismissed" }> }

export default function PwaStatus() {
  const [online, setOnline] = useState(navigator.onLine);
  const [prompt, setPrompt] = useState<InstallPrompt | null>(null);
  const [help, setHelp] = useState(false);
  const [worker, setWorker] = useState<ServiceWorker | null>(null);
  const [installed, setInstalled] = useState(() => window.matchMedia("(display-mode: standalone)").matches);
  useEffect(() => {
    const connected = () => setOnline(true);
    const disconnected = () => setOnline(false);
    const installable = (event: Event) => { event.preventDefault(); setPrompt(event as InstallPrompt); };
    const didInstall = () => { setPrompt(null); setInstalled(true); setHelp(false); };
    const updateReady = () => { void navigator.serviceWorker.getRegistration().then(registration => setWorker(registration?.waiting ?? null)); };
    window.addEventListener("online", connected);
    window.addEventListener("offline", disconnected);
    window.addEventListener("beforeinstallprompt", installable);
    window.addEventListener("appinstalled", didInstall);
    window.addEventListener("aurelio-update-ready", updateReady);
    if ("serviceWorker" in navigator) updateReady();
    return () => {
      window.removeEventListener("online", connected); window.removeEventListener("offline", disconnected);
      window.removeEventListener("beforeinstallprompt", installable); window.removeEventListener("appinstalled", didInstall);
      window.removeEventListener("aurelio-update-ready", updateReady);
    };
  }, []);
  if (online && installed && !worker) return null;
  return <div className="pwa-status" role="status">
    {!online ? <span>Offline · the app shell is available, but financial data and trading controls require a connection. Any values still on screen are from before disconnecting.</span> : <span>Aurelio / Private investment office</span>}
    {!installed && <button className="ml-auto" onClick={() => {
      if (!prompt) { setHelp(current => !current); return; }
      void prompt.prompt().then(() => prompt.userChoice).then(choice => { if (choice.outcome === "accepted") setInstalled(true); setPrompt(null); });
    }}>Install app</button>}
    {worker && <button onClick={() => { navigator.serviceWorker.addEventListener("controllerchange", () => location.reload(), { once: true }); worker.postMessage("ACTIVATE_UPDATE"); }}>Update available · reload</button>}
    {help && <span className="w-full">Use your browser's “Install app” menu, or Share → Add to Home Screen on iPhone/iPad. Installation requires HTTPS (or localhost).</span>}
  </div>;
}
