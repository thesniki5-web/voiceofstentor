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

(function () {
  var status = document.querySelector(".copy-status");
  function say(msg) {
    if (!status) return;
    status.textContent = msg;
    clearTimeout(say.t);
    say.t = setTimeout(function () { status.textContent = ""; }, 2500);
  }
  function copy(text) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      return navigator.clipboard.writeText(text);
    }
    return new Promise(function (resolve, reject) {
      var ta = document.createElement("textarea");
      ta.value = text;
      ta.setAttribute("readonly", "");
      ta.style.position = "absolute";
      ta.style.left = "-9999px";
      document.body.appendChild(ta);
      ta.select();
      try { document.execCommand("copy") ? resolve() : reject(); } catch (e) { reject(e); }
      document.body.removeChild(ta);
    });
  }
  function base() { return location.href.split("#")[0]; }

  document.querySelectorAll("[data-share]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var url = base();
      if (navigator.share) {
        navigator.share({ title: document.title, url: url }).catch(function () {});
      } else {
        copy(url).then(function () { say("Link copied"); }, function () { say(url); });
      }
    });
  });

  document.querySelectorAll("[data-copy-hash]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var url = base() + "#" + btn.getAttribute("data-copy-hash");
      copy(url).then(function () { say("Chapter link copied"); }, function () { say(url); });
    });
  });

  function seekFromHash() {
    var m = /(?:^#|&)t=(\d+)/.exec(location.hash);
    var audio = document.getElementById("episode-audio");
    if (!m || !audio) return;
    var s = parseInt(m[1], 10);
    function apply() { try { audio.currentTime = s; } catch (e) {} }
    if (audio.readyState >= 1) { apply(); }
    else {
      audio.addEventListener("loadedmetadata", function once() {
        audio.removeEventListener("loadedmetadata", once);
        apply();
      });
      audio.preload = "metadata";
      audio.load();
    }
  }
  window.addEventListener("hashchange", seekFromHash);
  seekFromHash();
})();
