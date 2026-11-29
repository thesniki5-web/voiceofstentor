(function () {
  var head = document.querySelector(".masthead");

  function pulse() {
    if (!head || window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    head.classList.remove("is-pulsing");
    void head.offsetWidth;
    head.classList.add("is-pulsing");
  }

  if (head) {
    head.addEventListener("animationend", function () {
      head.classList.remove("is-pulsing");
    });
  }

  function audioById(id) {
    return document.getElementById(id || "episode-audio");
  }

  document.querySelectorAll("[data-play-audio]").forEach(function (btn) {
    var audio = audioById(btn.getAttribute("data-play-audio"));
    if (!audio) return;

    function sync() {
      var playing = !audio.paused;
      btn.setAttribute("aria-pressed", playing ? "true" : "false");
      var playLabel = btn.getAttribute("data-label-play") || "Listen";
      var pauseLabel = btn.getAttribute("data-label-pause") || "Pause";
      btn.setAttribute("aria-label", playing ? pauseLabel : playLabel);
    }

    btn.addEventListener("click", function () {
      if (audio.paused) {
        audio.play();
      } else {
        audio.pause();
      }
    });

    audio.addEventListener("play", sync);
    audio.addEventListener("pause", sync);
    sync();
  });

  document.querySelectorAll("audio").forEach(function (audio) {
    audio.addEventListener("play", pulse);
  });

  document.querySelectorAll("[data-seek]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var audio = audioById(btn.getAttribute("data-audio") || "episode-audio");
      var seconds = parseFloat(btn.getAttribute("data-seek"));
      if (!audio || isNaN(seconds)) return;

      function seekAndPlay() {
        try {
          audio.currentTime = seconds;
        } catch (err) {
          /* ignore until metadata is ready */
        }
        var playPromise = audio.play();
        if (playPromise && playPromise.catch) playPromise.catch(function () {});
      }

      if (audio.readyState >= 1) {
        seekAndPlay();
      } else {
        audio.addEventListener("loadedmetadata", function onMeta() {
          audio.removeEventListener("loadedmetadata", onMeta);
          seekAndPlay();
        });
        audio.load();
      }
    });
  });
})();
