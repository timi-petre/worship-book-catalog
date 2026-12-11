/* Animațiile de pe pagina principală (assets/animatii/).
 *
 * Un clip rulează doar cât se vede cel puțin pe sfert și se oprește când iese
 * din ecran: șase clipuri pornite deodată ar descărca tot de la încărcare și
 * ar ține procesorul ocupat degeaba. Cu mișcarea redusă nu pornește niciunul
 * și rămâne posterul. Fără JavaScript, la fel: în HTML nu există `autoplay`,
 * tocmai ca mișcarea redusă să nu vadă nicio clipă de redare.
 *
 * Butonul „Oprește animațiile" (WCAG 2.2.2: mișcarea care ține peste 5 secunde
 * se poate opri) oprește toate clipurile și le ține oprite; alegerea se ține
 * în localStorage. Butonul stă ascuns în HTML și apare doar aici, fiindcă fără
 * JavaScript n-ar avea ce opri.
 */
(function () {
  'use strict';

  var clips = Array.prototype.slice.call(document.querySelectorAll('.clip video'));
  if (!clips.length || !('IntersectionObserver' in window)) return;

  var reduced = window.matchMedia('(prefers-reduced-motion: reduce)');
  var btn = document.getElementById('clipuri-toggle');
  var KEY = 'clipuri-oprite';

  function load() {
    // localStorage lipsește sau e refuzat (navigare privată, cookie-uri oprite):
    // atunci alegerea ține doar cât pagina.
    try { return window.localStorage.getItem(KEY) === '1'; } catch (e) { return false; }
  }
  function save(v) {
    try { window.localStorage.setItem(KEY, v ? '1' : '0'); } catch (e) {}
  }

  var stopped = load();

  var io = new IntersectionObserver(function (entries) {
    entries.forEach(function (e) {
      if (e.isIntersecting && !reduced.matches && !stopped) {
        // play() e refuzat, de pildă, în modul de economisire pe iPhone:
        // atunci rămâne posterul, fără eroare în consolă.
        var p = e.target.play();
        if (p && p.catch) p.catch(function () {});
      } else {
        e.target.pause();
      }
    });
  }, { threshold: 0.25 });

  function watch() {
    clips.forEach(function (v) {
      // Observarea luată de la capăt trimite starea de acum a fiecărui clip.
      io.unobserve(v);
      io.observe(v);
    });
    paint();
  }

  function paint() {
    if (!btn) return;
    // Cu mișcarea redusă nu rulează nimic, deci nu e nimic de oprit.
    btn.hidden = reduced.matches;
    btn.setAttribute('aria-pressed', stopped ? 'true' : 'false');
    btn.textContent = stopped ? 'Pornește animațiile' : 'Oprește animațiile';
  }

  if (btn) {
    btn.addEventListener('click', function () {
      stopped = !stopped;
      save(stopped);
      // Fără să așteptăm observatorul: oprirea se vede pe loc.
      if (stopped) clips.forEach(function (v) { v.pause(); });
      watch();
    });
  }

  watch();
  // Safari mai vechi de 14 n-are addEventListener pe MediaQueryList.
  if (reduced.addEventListener) reduced.addEventListener('change', watch);
})();
