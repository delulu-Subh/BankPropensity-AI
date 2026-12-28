(function () {
  "use strict";

  var navigation = document.getElementById("landing-navigation");
  var menuToggle = document.querySelector("[data-menu-toggle]");

  function setMenuOpen(open) {
    if (!navigation || !menuToggle) return;
    navigation.classList.toggle("is-open", open);
    menuToggle.setAttribute("aria-expanded", String(open));
    menuToggle.setAttribute(
      "aria-label",
      open ? "Close navigation menu" : "Open navigation menu"
    );
  }

  if (navigation && menuToggle) {
    menuToggle.addEventListener("click", function () {
      setMenuOpen(menuToggle.getAttribute("aria-expanded") !== "true");
    });

    navigation.addEventListener("click", function (event) {
      if (event.target.closest("a")) setMenuOpen(false);
    });

    document.addEventListener("click", function (event) {
      if (
        menuToggle.getAttribute("aria-expanded") === "true" &&
        !navigation.contains(event.target) &&
        !menuToggle.contains(event.target)
      ) {
        setMenuOpen(false);
      }
    });

    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && menuToggle.getAttribute("aria-expanded") === "true") {
        setMenuOpen(false);
        menuToggle.focus();
      }
    });

    window.addEventListener("resize", function () {
      if (window.innerWidth > 930) setMenuOpen(false);
    });
  }

  var reducedMotion = window.matchMedia &&
    window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  var revealTargets = document.querySelectorAll(
    ".landing-capability-bar, .landing-feature-card, .workflow-step, " +
    ".methodology-points article, .landing-final-cta"
  );

  if (revealTargets.length && !reducedMotion && "IntersectionObserver" in window) {
    document.documentElement.classList.add("landing-motion-ready");
    revealTargets.forEach(function (element) {
      element.setAttribute("data-reveal", "");
    });

    var observer = new IntersectionObserver(function (entries, activeObserver) {
      entries.forEach(function (entry) {
        if (entry.isIntersecting) {
          entry.target.classList.add("is-visible");
          activeObserver.unobserve(entry.target);
        }
      });
    }, { threshold: 0.12, rootMargin: "0px 0px -24px 0px" });

    revealTargets.forEach(function (element) {
      observer.observe(element);
    });
  }
})();
