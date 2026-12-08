import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import './index.css'
import './fund.css'
import App from './App.tsx'
import PaperKiosk from './components/PaperKiosk.tsx'
import { followTheme } from './themeRoot.ts'
import { registerPwa } from './registerPwa.ts'

// index.html chose the theme before the first paint; from here on it follows
// the system and the reader's choice.
followTheme()
const kiosk = new URLSearchParams(window.location.search).get("kiosk") === "1";
if (kiosk) {
  // A kiosk has no visible "Update" button: take a waiting worker immediately,
  // check every minute, and hard-reload periodically as a last resort.
  const check = () => {
    void navigator.serviceWorker?.getRegistration().then(registration => {
      if (!registration) return;
      void registration.update();
      registration.waiting?.postMessage("ACTIVATE_UPDATE");
    }).catch(() => {});
  };
  navigator.serviceWorker?.addEventListener("controllerchange", () => window.location.reload());
  window.addEventListener("online", check);
  window.setInterval(check, 60_000);
  window.setInterval(() => window.location.reload(), 15 * 60_000);
}

registerPwa()

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    {kiosk ? <PaperKiosk /> : <App />}
  </StrictMode>,
)
