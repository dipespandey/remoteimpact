// An email with neither follow-up box ticked is rejected by the server; say so before the form leaves the page.
(function () {
  const MESSAGE = 'Tick at least one box so we know how to use your email.';
  document.querySelectorAll('form').forEach(function (form) {
    const email = form.querySelector('input[name="email"]');
    const contact = form.querySelector('input[name="contact_consent"]');
    const updates = form.querySelector('input[name="marketing_opt_in"]');
    if (!email || !contact || !updates) return;
    const note = document.createElement('p');
    note.className = 'help text-red-700';
    note.setAttribute('role', 'alert');
    note.hidden = true;
    note.textContent = MESSAGE;
    (updates.closest('label') || updates).after(note);
    const check = function () {
      const missing = email.value.trim() !== '' && !contact.checked && !updates.checked;
      contact.setCustomValidity(missing ? MESSAGE : '');
      if (!missing) note.hidden = true;
    };
    contact.addEventListener('invalid', function () { note.hidden = false; });
    ['input', 'change'].forEach(function (type) { form.addEventListener(type, check); });
    form.addEventListener('click', check, true);
    check();
  });
})();
