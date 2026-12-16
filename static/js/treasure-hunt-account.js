(() => {
  const form = document.querySelector('[data-hunt-account-form]');
  if (!form) return;
  const popup = document.querySelector('[data-account-popup]');
  const mode = form.elements.mode;
  const submit = form.querySelector('[data-account-submit]');
  const error = form.querySelector('[data-account-error]');
  const heading = document.getElementById('hunt-account-title');
  let sending = false;
  function setPasswordVisibility(button, visible) {
    const input = document.getElementById(button.dataset.accountPassword);
    if (!input) return;
    input.type = visible ? 'text' : 'password';
    button.setAttribute('aria-pressed', String(visible));
    const label = input.name === 'confirm_password' ? 'confirm password' : 'password';
    button.setAttribute('aria-label', (visible ? 'Hide ' : 'Show ') + label);
    button.querySelector('i').className = visible ? 'fas fa-eye-slash' : 'fas fa-eye';
  }
  form.querySelectorAll('[data-account-password]').forEach(button => {
    button.addEventListener('click', () => setPasswordVisibility(button, button.getAttribute('aria-pressed') !== 'true'));
  });
  function update() {
    form.querySelectorAll('[data-account-password]').forEach(button => setPasswordVisibility(button, false));
    const create = mode.value === 'create';
    heading.textContent = create ? 'Create your account' : 'Sign in to continue';
    form.querySelectorAll('[data-account-create-field]').forEach(el => { el.hidden = !create; });
    form.elements.name.required = create;
    form.elements.confirm_password.required = create;
    form.elements.otp.required = create;
    form.elements.otp.disabled = !create;
    form.elements.password.minLength = create ? 8 : 1;
    form.elements.password.autocomplete = create ? 'new-password' : 'current-password';
    submit.textContent = create ? 'Verify OTP & create account' : 'Sign in & continue';
    error.hidden = true;
  }
  const sendOTP = form.querySelector('[data-account-send-otp]');
  const otpStatus = form.querySelector('[data-account-otp-status]');
  let resendAt = 0;
  sendOTP.addEventListener('click', async () => {
    if (Date.now() < resendAt) { otpStatus.textContent = 'Please wait before resending.'; return; }
    if (!form.elements.phone.reportValidity()) return;
    sendOTP.disabled = true;
    otpStatus.textContent = 'Sending OTP...';
    try {
      const data = new FormData(); data.set('phone', form.elements.phone.value);
      const response = await fetch(form.dataset.otpSendUrl, {method:'POST', credentials:'same-origin',
        headers:{'X-CSRFToken':form.elements.csrfmiddlewaretoken.value}, body:data});
      const result = await response.json();
      otpStatus.textContent = result.message || result.error || 'Could not send OTP. Please try again.';
      if (result.success) {
        resendAt = Date.now() + 60000;
        sendOTP.textContent = 'Resend OTP';
        form.elements.otp.value = '';
        form.elements.otp.focus();
      }
    } catch (_) { otpStatus.textContent = 'Could not send OTP. Please try again.'; }
    finally { sendOTP.disabled = false; }
  });
  form.elements.phone.addEventListener('input', () => { form.elements.otp.value = ''; otpStatus.textContent = ''; });
  mode.addEventListener('change', update);
  document.querySelectorAll('[data-hunt-account]').forEach(link => link.addEventListener('click', event => {
    if (!popup || typeof popup.showModal !== 'function') return;
    event.preventDefault();
    form.elements.intent.value = link.dataset.huntAccount;
    document.querySelector('[data-account-description]').textContent = link.dataset.huntAccount === 'shop'
      ? 'Create an account or sign in, then register your shop. Your name and phone will be filled automatically.'
      : 'Create an account or sign in, then start or continue your Treasure Hunt.';
    update();
    popup.showModal();
  }));
  document.querySelector('[data-account-close]')?.addEventListener('click', () => popup.close());
  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (sending || !form.reportValidity()) return;
    sending = true; submit.disabled = true; error.hidden = true;
    try {
      const response = await fetch(form.action, {method: 'POST', credentials: 'same-origin',
        headers: {'X-Requested-With': 'XMLHttpRequest', 'X-CSRFToken': form.elements.csrfmiddlewaretoken.value}, body: new FormData(form)});
      const result = await response.json();
      if (result.success) { location.assign(result.url); return; }
      error.textContent = Object.values(result.errors || {}).flat().map(item => item.message).join(' ') || 'Please check your details and try again.';
      error.hidden = false;
    } catch (_) { error.textContent = 'Could not connect. Please try again.'; error.hidden = false; }
    finally { sending = false; submit.disabled = false; }
  });
  update();
})();
