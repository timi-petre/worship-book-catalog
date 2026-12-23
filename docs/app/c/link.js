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
   una mai veche, pagina spune să o instalezi sau s-o actualizezi.

   #c=ABC234 e linkul scurt al butonului „Trimite” (SharePayload.encodeCode):
   doar codul programului. Codul NU e secret (stă și în textul mesajului),
   deci e singurul lucru din fragment scris pe pagină, prin textContent și
   doar după ce are exact forma unui cod (alfabetul și lungimea din
   lib/utils/share_code.dart): pe el îl tastează cine are o aplicație
   veche, care nu citește #c=. Butonul îl mută în
   cantaridelauda://program?c=..., ca la program. Nicio cerere de rețea,
   nicio stocare.

   ?s#c=ABC234 e linkul scurt al unei singure cântări (SharePayload.isSongCode,
   ADR-0067): pagina spune „cântare” și NU arată codul, fiindcă tastat în
   aplicație ar deschide un program. Butonul duce la
   cantaridelauda://program/s?c=...: semnul trece în cale, ca query-ul să
   rămână exact c=COD și pentru o aplicație care nu știe semnul.

   Aceeași regulă ca în aplicație (SharePayload.tryDecode), probată de
   test/site/link_js_test.dart pe aceleași adrese: întâi se decodează doar
   %XX-urile caracterelor nerezervate (A-Z a-z 0-9 - . _ ~), cum face
   Uri.parse în Dart; un fragment care începe cu „c=” e DOAR link scurt
   (nici carte, nici program, chiar dacă poartă și b= sau d=), bun numai
   când după „c=” stă exact un cod. */
(function () {
  function plain(text) {
    return text.replace(/%([0-9A-Fa-f]{2})/g, function (m, h) {
      var ch = String.fromCharCode(parseInt(h, 16));
      return /^[A-Za-z0-9._~-]$/.test(ch) ? ch : m;
    });
  }
  var raw = plain(location.hash.slice(1));
  var song = /(^|&)s(=|&|$)/.test(plain(location.search.slice(1)));
  var hash = new URLSearchParams(location.hash.slice(1));
  var base64url = /^[A-Za-z0-9_-]+=*$/;
  var shortLink = /^c=/.test(raw);
  var code = /^c=([ABCDEFGHJKMNPQRSTUVWXYZ2-9]{6})$/.exec(raw);
  var c = code ? code[1] : '';
  var d = hash.get('d') || '';
  var b = hash.get('b') || '';
  var block = shortLink
    ? c
      ? song
        ? 'cu-cantare'
        : 'cu-cod'
      : 'fara-link'
    : base64url.test(b)
      ? 'cu-carte'
      : base64url.test(d)
        ? 'cu-link'
        : 'fara-link';
  document.getElementById(block).hidden = false;
  if (block === 'cu-cod') {
    document.getElementById('cod').textContent = c;
    document.getElementById('deschide-cod').href =
      'cantaridelauda://program?c=' + c;
  }
  if (block === 'cu-cantare') {
    document.getElementById('deschide-cantare').href =
      'cantaridelauda://program/s?c=' + c;
  }
  if (block === 'cu-link') {
    document.getElementById('deschide').href =
      'cantaridelauda://program?d=' + encodeURIComponent(d);
  }
  if (block === 'cu-carte') {
    document.getElementById('deschide-carte').href =
      'cantaridelauda://program?b=' + encodeURIComponent(b);
  }
})();
