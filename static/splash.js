
(() => {
  const splash = document.getElementById("splash");
  const image = splash?.querySelector("img");
  if (!image) return;
  const readyAt = performance.now();
  const settle = () => {
    if (!image.naturalWidth) image.hidden = true;
  };
  if (image.complete) settle();
  else {
    image.addEventListener("load", settle, { once: true });
    image.addEventListener("error", settle, { once: true });
  }

  let scheduled = false;
  let fallback;
  const imageSettled = image.complete ? Promise.resolve() : new Promise((resolve) => {
    image.addEventListener("load", resolve, { once: true });
    image.addEventListener("error", resolve, { once: true });
    setTimeout(resolve, 2400);
  });
  async function finish() {
    if (scheduled) return;
    scheduled = true;
    clearTimeout(fallback);
    await imageSettled;
    const earliest = Math.max(0, 1200 - (performance.now() - readyAt));
    setTimeout(() => {
      splash.classList.add("hide-splash");
      setTimeout(() => {
        splash.hidden = true;
        document.getElementById("site").inert = false;
      }, 190);
    }, earliest);
  }

  document.addEventListener("arena:ready", finish, { once: true });
  fallback = setTimeout(() => {
    const notice = document.getElementById("notice");
    if (notice?.hidden) {
      notice.textContent = "Fire Arena is taking longer to connect. You can still browse the store.";
      notice.hidden = false;
    }
    finish();
  }, 8500);
})();
