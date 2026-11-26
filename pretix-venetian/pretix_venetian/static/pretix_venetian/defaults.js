// Default the phone country code to Malta (+356) for this Malta event.
// pretix derives the default from the event region, which must stay GB for
// British date formats. Only touches a phone field that is still empty.
document.addEventListener('DOMContentLoaded', function () {
  document.querySelectorAll('select').forEach(function (select) {
    if (select.value !== '+44' || !select.querySelector('option[value="+356"]')) return;
    var number = select.parentElement && select.parentElement.querySelector('input[type="text"], input[type="tel"]');
    if (!number || number.value.trim() === '') select.value = '+356';
  });
});
