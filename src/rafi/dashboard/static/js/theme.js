// 화면 색상: 켜자마자(그리기 전에) 저장된 선택을 적용해 깜빡임을 막는다.
// 선택은 이 브라우저에만 저장한다. 저장된 값이 없으면 운영체제 설정(prefers-color-scheme)을 따른다.
(function (RaFi) {
  "use strict";

  const KEY = "rafi.theme"; // "dark" | "light" | 없음(운영체제를 따름)
  const query = window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)") : null;
  const listeners = [];

  function saved() {
    try {
      const value = localStorage.getItem(KEY);
      return value === "dark" || value === "light" ? value : null;
    } catch (error) {
      return null; // 저장소를 못 쓰는 환경에서는 운영체제를 따른다
    }
  }

  function effective() {
    return saved() || (query && query.matches ? "dark" : "light");
  }

  function apply() {
    const choice = saved();
    if (choice) document.documentElement.setAttribute("data-theme", choice);
    else document.documentElement.removeAttribute("data-theme");
    listeners.forEach((fn) => fn());
  }

  // mode: "dark" | "light" | null(운영체제를 따름)
  function set(mode) {
    try {
      if (mode) localStorage.setItem(KEY, mode);
      else localStorage.removeItem(KEY);
    } catch (error) {
      // 저장하지 못해도 지금 화면에는 적용한다
      if (mode) document.documentElement.setAttribute("data-theme", mode);
    }
    apply();
  }

  if (query && query.addEventListener) query.addEventListener("change", apply);
  apply();

  RaFi.theme = { effective, isOverridden: () => saved() !== null, set, onChange: (fn) => listeners.push(fn) };
})((window.RaFi = window.RaFi || {}));
