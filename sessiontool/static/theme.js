// 放在 <head> 里同步执行的一小段：在页面绘制前就要定下来的事
(() => {
  // 应用上次手动选的主题；没选过就跟随系统
  try {
    const t = localStorage.getItem('theme');
    if (t === 'light' || t === 'dark') document.documentElement.dataset.theme = t;
  } catch {}
  // 页面切换的过渡被浏览器跳过时（比如标签页在后台），会留下一条没人接的错误，这里接住
  const quiet = e => {
    const vt = e.viewTransition;
    if (!vt) return;
    for (const p of [vt.ready, vt.finished, vt.updateCallbackDone]) p?.catch?.(() => {});
  };
  window.addEventListener('pagereveal', quiet);
  window.addEventListener('pageswap', quiet);
})();
