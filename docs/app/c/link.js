/* Pagina de rezervă a linkului de partajare, vezi c/index.html și, în
   aplicație, lib/services/share_payload.dart (singurul loc care scrie și
   citește payload-ul).

   Scriptul NU decodează payload-ul și nu scrie nimic din el pe pagină: doar
   îl mută, neschimbat, din fragmentul adresei https în adresa veche,
   cantaridelauda://program?d=..., pe care o înțelege și o aplicație mai
   veche de 1.6.0 (cea fără linkuri https). Validarea adevărată o face
   aplicația, cu plafonul ei de lungime; aici doar forma base64url decide
   care mesaj se vede. Textele stau toate în index.html.

   #b=... e linkul cărții bisericii (ADR-0038): adresa cărții, un secret,
   nu se decodează și nu se scrie pe pagină. Ca la program, se mută
   neschimbată în cantaridelauda://program?b=..., doar în href-ul butonului
   „Deschide în aplicație”, pentru linkul deschis în browser cu aplicația
   instalată; o citește SharePayload.tryDecodeBook. Fără aplicație, sau cu
   una mai veche, pagina spune să o instalezi sau s-o actualizezi. */
(function () {
  var hash = new URLSearchParams(location.hash.slice(1));
  var base64url = /^[A-Za-z0-9_-]+=*$/;
  var d = hash.get('d') || '';
  var b = hash.get('b') || '';
  var block = base64url.test(b)
    ? 'cu-carte'
    : base64url.test(d)
      ? 'cu-link'
      : 'fara-link';
  document.getElementById(block).hidden = false;
  if (block === 'cu-link') {
    document.getElementById('deschide').href =
      'cantaridelauda://program?d=' + encodeURIComponent(d);
  }
  if (block === 'cu-carte') {
    document.getElementById('deschide-carte').href =
      'cantaridelauda://program?b=' + encodeURIComponent(b);
  }
})();
