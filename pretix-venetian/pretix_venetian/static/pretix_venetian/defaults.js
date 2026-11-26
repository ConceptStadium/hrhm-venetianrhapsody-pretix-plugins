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

// Bundled lines (e.g. the Ball tickets inside the Two-Night Escape) carry a
// price of 0.00. Show "Included" instead. Only add-on lines (pretix marks them
// with .addon-signifier) whose price cell is exactly zero are changed, so paid
// upgrades and standalone tickets keep their prices.
document.addEventListener('DOMContentLoaded', function () {
  document.querySelectorAll('.cart-row').forEach(function (row) {
    if (!row.querySelector('.addon-signifier')) return;
    row.querySelectorAll('.price').forEach(function (cell) {
      if (/^\s*€\s?0[.,]00\s*$/.test(cell.textContent)) {
        cell.textContent = 'Included';
        cell.classList.add('vr-included');
      }
    });
  });
});
