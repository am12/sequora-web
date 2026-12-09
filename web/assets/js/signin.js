// Email sign-in with a one-time code, used on the landing page and in the workspace.
import { api, getConfig } from './api.js?v=20261209-email3';
import { h } from './dom.js';

// Cloudflare Turnstile, when the deployment configures a site key.
let turnstileScript;
function loadTurnstile() {
  if (typeof window.turnstile?.render === 'function') return Promise.resolve(window.turnstile);
  turnstileScript ??= new Promise((resolve, reject) => {
    const s = document.createElement('script');
    let timer;
    const fail = () => {
      clearTimeout(timer);
      s.onload = s.onerror = null;
      s.remove();
      turnstileScript = null;
      reject(new Error('Verification could not load.'));
    };
    s.src = 'https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit';
    s.async = true;
    // The load event already guarantees that the explicit-render API is ready.
    // Cloudflare throws if ready() is used with an async/defer script tag.
    s.onload = () => {
      if (typeof window.turnstile?.render !== 'function') return fail();
      clearTimeout(timer);
      resolve(window.turnstile);
    };
    s.onerror = fail;
    timer = setTimeout(fail, 15000);
    document.head.append(s);
  });
  return turnstileScript;
}

export function mountSignIn(root, { onSignedIn }) {
  let email = '';
  let challenge = null; // { widgetId, token }

  const error = h('p', { class: 'form-error', role: 'alert', hidden: true });
  const showError = (msg) => { error.textContent = msg || ''; error.hidden = !msg; };

  function clearChallenge() {
    if (challenge?.widgetId != null) window.turnstile?.remove(challenge.widgetId);
    challenge = null;
  }

  function busy(button, on, label) {
    button.disabled = on;
    button.textContent = on ? label : button.dataset.label;
  }

  async function emailStep() {
    clearChallenge();
    let cfg;
    try { cfg = await getConfig(); }
    catch (err) { root.replaceChildren(error); showError(`Sign-in could not load. Reload the page to try again. ${err.message}`); return; }
    const input = h('input', { class: 'input', type: 'email', name: 'email', autocomplete: 'email', required: true,
      placeholder: 'you@institution.edu', value: email, 'aria-label': 'Email' });
    const button = h('button', { class: 'btn btn-primary', type: 'submit', dataset: { label: 'Continue with email' } }, 'Continue with email');
    const check = cfg.turnstile_site_key ? h('div', { class: 'turnstile' }) : null;
    const verificationStatus = check ? h('p', { class: 'form-note', role: 'status', 'aria-live': 'polite' }, 'Loading verification…') : null;
    const retry = check ? h('button', { class: 'switch', type: 'button', hidden: true, onclick: () => {
      email = input.value.trim(); showError(''); emailStep();
    } }, 'Retry verification') : null;
    const form = h('form', { class: 'signin', novalidate: true },
      h('label', { class: 'field' }, h('span', { class: 'field-label' }, 'Email'), input),
      check, verificationStatus, retry, button, error,
      h('p', { class: 'form-note' }, 'We will send you a six-digit code. No password needed.'));
    if (check) {
      const active = { token: '' };
      challenge = active;
      button.disabled = true;
      function unavailable(message) {
        if (challenge !== active) return;
        active.token = ''; button.disabled = true;
        verificationStatus.textContent = 'Verification needs attention.';
        retry.hidden = false;
        showError(message);
      }
      loadTurnstile().then((turnstile) => {
        if (challenge !== active || !check.isConnected) return;
        active.widgetId = turnstile.render(check, {
          sitekey: cfg.turnstile_site_key,
          action: cfg.turnstile_action || 'signin',
          theme: 'light',
          callback: (token) => {
            if (challenge !== active) return;
            active.token = token; button.disabled = false; showError('');
            verificationStatus.textContent = 'Verification complete. Continue with your email address.';
            retry.hidden = true;
          },
          // A token is single-use and short-lived; clear it and let the widget
          // issue a fresh one rather than send one the server will refuse.
          'expired-callback': () => unavailable('Verification expired. Complete the new check or select Retry verification.'),
          'timeout-callback': () => unavailable('Verification timed out. Select Retry verification to try again.'),
          'error-callback': (code) => {
            if (challenge !== active) return true;
            const configurationError = ['110100', '110110', '110200', '400020', '400021', '400070'].includes(String(code));
            unavailable(configurationError
              ? `Sign-in verification is unavailable because of a site configuration error (${code}). Please contact the site administrator.`
              : 'The verification check could not be completed. Select Retry verification to try again.');
            return true;
          },
        });
        if (!active.token) {
          verificationStatus.textContent = 'Complete the verification check to continue.';
          retry.hidden = false;
        }
      }).catch(() => {
        unavailable('The verification check could not load. Select Retry verification to try again. If it stays blocked, allow challenges.cloudflare.com in your browser.');
      });
    }
    form.addEventListener('submit', async (ev) => {
      ev.preventDefault();
      showError('');
      email = input.value.trim();
      if (!email || !input.checkValidity()) return showError('Enter your full email address, for example you@institution.edu.');
      if (cfg.turnstile_site_key && !challenge?.token) return showError('Please complete the verification check.');
      busy(button, true, 'Sending…');
      try {
        const res = await api('api/auth/start', { method: 'POST', body: { email, turnstile: challenge?.token } });
        codeStep(res.dev_code);
      } catch (err) {
        showError(err.message);
        busy(button, false);
        if (challenge) {
          challenge.token = ''; button.disabled = true;
          verificationStatus.textContent = 'Complete a fresh verification check to try again.';
          retry.hidden = false;
          window.turnstile?.reset(challenge.widgetId);
        }
      }
    });
    root.replaceChildren(form);
    input.focus({ preventScroll: true });
  }

  async function codeStep(devCode) {
    clearChallenge();
    const input = h('input', { class: 'input code-input', name: 'code', inputmode: 'numeric', autocomplete: 'one-time-code',
      maxlength: '6', pattern: '[0-9]*', placeholder: '000000', 'aria-label': 'Verification code' });
    if (devCode) input.value = devCode;
    const button = h('button', { class: 'btn btn-primary', type: 'submit', dataset: { label: 'Verify and continue' } }, 'Verify and continue');
    const cfg = await getConfig();
    const form = h('form', { class: 'signin', novalidate: true },
      h('p', { class: 'form-note' }, 'Enter the code sent to ', h('b', {}, email), '.'),
      devCode && cfg.dev_codes ? h('p', { class: 'dev-code' }, `Local mode, no email is sent. Your code is ${devCode}.`) : null,
      h('label', { class: 'field' }, h('span', { class: 'field-label' }, 'Verification code'), input),
      button, error,
      h('div', { class: 'row' },
        h('button', { class: 'switch', type: 'button', onclick: () => { showError(''); emailStep(); } }, 'Use another email'),
        h('button', { class: 'switch', type: 'button', onclick: resend }, 'Send a new code')));
    async function resend() {
      showError('');
      if (cfg.turnstile_site_key) {
        // A Turnstile token is single-use; go back to the email step for a fresh check.
        return emailStep();
      }
      try {
        const res = await api('api/auth/start', { method: 'POST', body: { email } });
        if (res.dev_code) input.value = res.dev_code;
        showError('');
        input.focus();
      } catch (err) { showError(err.message); }
    }
    form.addEventListener('submit', async (ev) => {
      ev.preventDefault();
      showError('');
      busy(button, true, 'Verifying…');
      try {
        const res = await api('api/auth/verify', { method: 'POST', body: { email, code: input.value } });
        clearChallenge();
        onSignedIn(res.me);
      } catch (err) {
        showError(err.message);
        busy(button, false);
      }
    });
    root.replaceChildren(form);
    input.focus({ preventScroll: true });
  }

  emailStep();
}
