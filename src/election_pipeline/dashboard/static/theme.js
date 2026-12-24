// A reader's light or dark choice, applied in <head> before the page paints so it does not
// flash the other theme. Without a saved choice the page follows the system setting (app.css).
try {
  const theme = localStorage.getItem("theme");
  if (theme === "light" || theme === "dark")
    document.documentElement.dataset.theme = theme;
} catch {
  // Storage blocked: follow the system setting.
}
