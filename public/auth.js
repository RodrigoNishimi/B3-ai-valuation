/* B3 AI Valuation — Authentication & Per-User Account Module */
(function () {
  'use strict';

  const authState = {
    authenticated: false,
    user: null,
    userCount: 0,
    googleAuthEnabled: false,
    loaded: false
  };

  function el(id) { return document.getElementById(id); }
  function toast(msg) {
    if (window.ValuationApp && typeof window.ValuationApp.showToast === 'function') {
      window.ValuationApp.showToast(msg);
    }
  }

  function initials(name) {
    const parts = String(name || '').trim().split(/\s+/).filter(Boolean);
    if (parts.length === 0) return '?';
    if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
    return (parts[0][0] + parts[parts.length - 1][0]).toUpperCase();
  }

  function shortName(name) {
    const first = String(name || '').trim().split(/\s+/)[0];
    return first ? first.slice(0, 14) : 'Conta';
  }

  function setStatus(msg, isError = true) {
    const box = el('authGateStatus');
    if (!box) return;
    if (!msg) {
      box.classList.add('hidden');
      box.textContent = '';
      return;
    }
    box.className = `ai-test-status ${isError ? 'err' : 'ok'}`;
    box.textContent = msg;
    box.classList.remove('hidden');
  }

  function switchAuthTab(tab) {
    const isReg = tab === 'register';
    document.querySelectorAll('.auth-tab').forEach(b => {
      const active = b.dataset.authTab === tab;
      b.classList.toggle('active', active);
      b.setAttribute('aria-selected', active ? 'true' : 'false');
    });
    const loginForm = el('authLoginForm');
    const regForm = el('authRegisterForm');
    if (loginForm) loginForm.classList.toggle('hidden', isReg);
    if (regForm) regForm.classList.toggle('hidden', !isReg);
    setStatus('');
  }

  function applyAuthUi() {
    const authed = Boolean(authState.authenticated && authState.user);
    const u = authState.user;

    document.querySelectorAll('.guest-only').forEach(n => n.classList.toggle('hidden', authed));
    document.querySelectorAll('.auth-only').forEach(n => {
      if (n.classList.contains('portfolio-only')) {
        const pv = el('portfolioView');
        const inPortfolio = pv && !pv.classList.contains('hidden');
        n.classList.toggle('hidden', !authed || !inPortfolio);
      } else {
        n.classList.toggle('hidden', !authed);
      }
    });

    if (authed && u) {
      const avEl = el('userAvatar');
      if (avEl) {
        const safeAvatarUrl = window.ValuationCore && typeof window.ValuationCore.sanitizeImageUrl === 'function'
          ? window.ValuationCore.sanitizeImageUrl(u.avatarUrl)
          : '';
        if (safeAvatarUrl) {
          const img = document.createElement('img');
          img.className = 'user-avatar-img';
          img.src = safeAvatarUrl;
          img.alt = '';
          img.referrerPolicy = 'no-referrer';
          img.addEventListener('error', () => { avEl.textContent = initials(u.name); }, { once: true });
          avEl.replaceChildren(img);
        } else {
          avEl.textContent = initials(u.name);
        }
      }
      if (el('userShortName')) el('userShortName').textContent = shortName(u.name);
      if (el('userMenuFullName')) el('userMenuFullName').textContent = u.name;
      if (el('userMenuEmail')) el('userMenuEmail').textContent = u.email;
      if (el('cfgAccName')) el('cfgAccName').value = u.name;
      if (el('cfgAccEmail')) el('cfgAccEmail').textContent = u.email;
      const gBadge = el('cfgAccGoogleBadge');
      if (gBadge) gBadge.classList.toggle('hidden', !u.hasGoogle);
      const curPwInp = el('cfgAccCurPw');
      const savePwBtn = el('btnSaveAccPassword');
      const hasPw = u.hasPassword !== false;
      if (curPwInp) curPwInp.classList.toggle('hidden', !hasPw);
      if (savePwBtn) savePwBtn.textContent = hasPw ? 'Alterar Senha da Conta' : 'Definir Senha da Conta';
    } else {
      const avEl = el('userAvatar');
      if (avEl) avEl.replaceChildren();
      if (el('userShortName')) el('userShortName').textContent = '';
      if (el('userMenuFullName')) el('userMenuFullName').textContent = '';
      if (el('userMenuEmail')) el('userMenuEmail').textContent = '';
      if (el('cfgAccName')) el('cfgAccName').value = '';
      if (el('cfgAccEmail')) el('cfgAccEmail').textContent = '--';
      if (el('cfgAccCurPw')) el('cfgAccCurPw').value = '';
      if (el('cfgAccNewPw')) el('cfgAccNewPw').value = '';
      if (el('cfgAccStatus')) el('cfgAccStatus').textContent = '';
      const gBadge = el('cfgAccGoogleBadge');
      if (gBadge) gBadge.classList.add('hidden');
    }

    const gate = el('authGateCard');
    const pfHeader = document.querySelector('#portfolioView .pf-header');
    const pfContent = el('portfolioContent');
    if (gate) gate.classList.toggle('hidden', authed);
    if (pfHeader) pfHeader.classList.toggle('hidden', !authed);
    if (!authed) {
      if (pfContent) pfContent.classList.add('hidden');
      const dd = el('userDropdownMenu');
      if (dd) dd.classList.add('hidden');
    }

    const cfgNotice = el('cfgGuestNotice');
    if (cfgNotice) cfgNotice.classList.toggle('hidden', authed);
  }

  function notifyListeners() {
    const snap = { ...authState, user: authState.user ? { ...authState.user } : null };
    if (window.ValuationApp && typeof window.ValuationApp.onAuthChanged === 'function') {
      window.ValuationApp.onAuthChanged(snap);
    }
    if (window.ValuationPortfolio && typeof window.ValuationPortfolio.onAuthChanged === 'function') {
      window.ValuationPortfolio.onAuthChanged(snap);
    }
  }

  async function refreshSession() {
    try {
      const resp = await fetch('/api/auth/me');
      if (resp.ok) {
        const data = await resp.json();
        authState.authenticated = Boolean(data.authenticated && data.user);
        authState.user = data.user || null;
        authState.userCount = Number(data.userCount || 0);
        authState.googleAuthEnabled = Boolean(data.googleAuthEnabled);
      }
    } catch {
      authState.authenticated = false;
      authState.user = null;
    } finally {
      authState.loaded = true;
      applyAuthUi();
    }
    return { ...authState };
  }

  function goToAuth(tab = 'login') {
    if (window.ValuationApp && typeof window.ValuationApp.switchMainView === 'function') {
      window.ValuationApp.switchMainView('portfolio');
    }
    switchAuthTab(tab);
    applyAuthUi();
    setTimeout(() => {
      const inp = tab === 'register' ? el('authRegName') : el('authLoginEmail');
      if (inp) inp.focus();
    }, 30);
  }

  function bindAuthEvents() {
    document.querySelectorAll('.auth-tab').forEach(btn => {
      btn.addEventListener('click', () => switchAuthTab(btn.dataset.authTab));
    });

    const googleBtn = el('btnAuthGoogle');
    if (googleBtn) {
      googleBtn.addEventListener('click', () => {
        if (!authState.googleAuthEnabled) {
          setStatus('Login com Google indisponível no momento. Tente entrar com e-mail e senha.');
          return;
        }
        window.location.href = '/api/auth/google/start';
      });
    }

    const openAuthBtn = el('btnOpenAuth');
    if (openAuthBtn) openAuthBtn.addEventListener('click', () => goToAuth('login'));

    const cfgGoLogin = el('btnCfgGoLogin');
    if (cfgGoLogin) {
      cfgGoLogin.addEventListener('click', () => {
        const sm = el('settingsModal');
        if (sm) sm.classList.add('hidden');
        goToAuth('login');
      });
    }

    const exploreBtn = el('btnGuestExploreRanking');
    if (exploreBtn) {
      exploreBtn.addEventListener('click', () => {
        if (window.ValuationApp && typeof window.ValuationApp.switchMainView === 'function') {
          window.ValuationApp.switchMainView('ranking');
        }
      });
    }

    const menuBtn = el('userMenuBtn');
    const menuDd = el('userDropdownMenu');
    if (menuBtn && menuDd) {
      menuBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        const open = menuDd.classList.toggle('hidden');
        menuBtn.setAttribute('aria-expanded', open ? 'false' : 'true');
      });
      document.addEventListener('click', (e) => {
        if (!e.target.closest('#userMenuWrap')) {
          menuDd.classList.add('hidden');
          menuBtn.setAttribute('aria-expanded', 'false');
        }
      });
    }

    const menuSettings = el('btnMenuSettings');
    if (menuSettings) {
      menuSettings.addEventListener('click', () => {
        if (menuDd) menuDd.classList.add('hidden');
        const settingsBtn = el('btnSettings');
        if (settingsBtn) settingsBtn.click();
      });
    }

    const loginForm = el('authLoginForm');
    if (loginForm) {
      loginForm.addEventListener('submit', async (e) => {
        e.preventDefault();
        const btn = el('btnAuthLogin');
        btn.disabled = true;
        btn.textContent = 'Entrando...';
        setStatus('');
        try {
          const resp = await fetch('/api/auth/login', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'ValuationIA' },
            body: JSON.stringify({
              email: el('authLoginEmail').value.trim(),
              password: el('authLoginPassword').value
            })
          });
          const res = await resp.json().catch(() => ({}));
          if (!resp.ok || !res.ok) {
            if (resp.status === 404 || resp.status === 405 || resp.status >= 500) {
              setStatus(`Erro no servidor (HTTP ${resp.status}). Tente novamente em instantes.`);
            } else {
              setStatus(res.error || res.detail || 'E-mail ou senha incorretos.');
            }
            return;
          }
          el('authLoginPassword').value = '';
          authState.authenticated = true;
          authState.user = res.user;
          applyAuthUi();
          notifyListeners();
          toast(`Bem-vindo(a), ${shortName(res.user.name)}!`);
        } catch (err) {
          setStatus('Erro de conexão: ' + err.message);
        } finally {
          btn.disabled = false;
          btn.textContent = 'Entrar';
        }
      });
    }

    const regForm = el('authRegisterForm');
    if (regForm) {
      regForm.addEventListener('submit', async (e) => {
        e.preventDefault();
        const pw = el('authRegPassword').value;
        const pw2 = el('authRegPasswordConfirm').value;
        if (pw.length < 8) {
          setStatus('A senha deve ter pelo menos 8 caracteres.');
          return;
        }
        if (pw !== pw2) {
          setStatus('As senhas digitadas não coincidem.');
          return;
        }
        const btn = el('btnAuthRegister');
        btn.disabled = true;
        btn.textContent = 'Criando conta...';
        setStatus('');
        try {
          const resp = await fetch('/api/auth/register', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'ValuationIA' },
            body: JSON.stringify({
              name: el('authRegName').value.trim(),
              email: el('authRegEmail').value.trim(),
              password: pw
            })
          });
          const res = await resp.json().catch(() => ({}));
          if (!resp.ok || !res.ok) {
            if (resp.status === 404 || resp.status === 405 || resp.status >= 500) {
              setStatus(`Erro no servidor (HTTP ${resp.status}). Tente novamente em instantes.`);
            } else {
              setStatus(res.error || res.detail || 'Não foi possível criar a conta.');
            }
            return;
          }
          el('authRegPassword').value = '';
          el('authRegPasswordConfirm').value = '';
          authState.authenticated = true;
          authState.user = res.user;
          applyAuthUi();
          notifyListeners();
          toast(`Conta criada com sucesso! Bem-vindo(a), ${shortName(res.user.name)}!`);
        } catch (err) {
          setStatus('Erro de conexão: ' + err.message);
        } finally {
          btn.disabled = false;
          btn.textContent = 'Criar Conta';
        }
      });
    }

    const logoutBtn = el('btnLogout');
    if (logoutBtn) {
      logoutBtn.addEventListener('click', async () => {
        if (menuDd) menuDd.classList.add('hidden');
        const mBtn = el('userMenuBtn');
        if (mBtn) mBtn.setAttribute('aria-expanded', 'false');
        let logoutOk = false;
        try {
          const lResp = await fetch('/api/auth/logout', {
            method: 'POST',
            headers: { 'X-Requested-With': 'ValuationIA' }
          });
          logoutOk = lResp.ok;
        } catch {
          logoutOk = false;
        }
        if (!logoutOk) {
          toast('Aviso: falha ao encerrar sessão no servidor. Feche o navegador ou tente sair novamente.');
          return;
        }
        authState.authenticated = false;
        authState.user = null;
        if (el('authLoginForm')) el('authLoginForm').reset();
        if (el('authRegisterForm')) el('authRegisterForm').reset();
        switchAuthTab('login');
        applyAuthUi();
        notifyListeners();
        await refreshSession();
        toast('Você saiu da sua conta.');
      });
    }

    const saveNameBtn = el('btnSaveAccName');
    if (saveNameBtn) {
      saveNameBtn.addEventListener('click', async () => {
        const statusEl = el('cfgAccStatus');
        const newName = (el('cfgAccName').value || '').trim();
        saveNameBtn.disabled = true;
        try {
          const resp = await fetch('/api/auth/profile', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'ValuationIA' },
            body: JSON.stringify({ name: newName })
          });
          const res = await resp.json().catch(() => ({}));
          if (resp.ok && res.ok) {
            authState.user = res.user;
            applyAuthUi();
            if (statusEl) { statusEl.textContent = 'Nome atualizado!'; statusEl.className = 'txt-green'; }
            toast('Nome da conta atualizado!');
          } else {
            if (statusEl) { statusEl.textContent = res.error || 'Erro ao atualizar nome.'; statusEl.className = 'txt-red'; }
          }
        } catch (err) {
          if (statusEl) { statusEl.textContent = 'Erro de conexão: ' + err.message; statusEl.className = 'txt-red'; }
        } finally {
          saveNameBtn.disabled = false;
        }
      });
    }

    const savePwBtn = el('btnSaveAccPassword');
    const pwForm = el('cfgAccPwForm');
    const handleSavePassword = async () => {
      const statusEl = el('cfgAccStatus');
      const newPw = el('cfgAccNewPw').value;
      if (newPw.length < 8) {
        if (statusEl) { statusEl.textContent = 'A nova senha deve ter pelo menos 8 caracteres.'; statusEl.className = 'txt-red'; }
        return;
      }
      if (savePwBtn) savePwBtn.disabled = true;
      try {
        const resp = await fetch('/api/auth/password', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'ValuationIA' },
          body: JSON.stringify({
            currentPassword: el('cfgAccCurPw').value,
            newPassword: newPw
          })
        });
        const res = await resp.json().catch(() => ({}));
        if (resp.ok && res.ok) {
          el('cfgAccCurPw').value = '';
          el('cfgAccNewPw').value = '';
          authState.user = res.user;
          applyAuthUi();
          if (statusEl) { statusEl.textContent = 'Senha alterada!'; statusEl.className = 'txt-green'; }
          toast('Senha da conta alterada com sucesso!');
        } else {
          if (statusEl) { statusEl.textContent = res.error || 'Erro ao alterar senha.'; statusEl.className = 'txt-red'; }
        }
      } catch (err) {
        if (statusEl) { statusEl.textContent = 'Erro de conexão: ' + err.message; statusEl.className = 'txt-red'; }
      } finally {
        if (savePwBtn) savePwBtn.disabled = false;
      }
    };
    if (pwForm) {
      pwForm.addEventListener('submit', (e) => {
        e.preventDefault();
        handleSavePassword();
      });
    } else if (savePwBtn) {
      savePwBtn.addEventListener('click', handleSavePassword);
    }
  }

  function handleOAuthReturnParams() {
    try {
      const qs = new URLSearchParams(window.location.search);
      const ok = qs.get('auth');
      const err = qs.get('auth_error');
      if (!ok && !err) return;
      if (ok === 'google_ok' && authState.authenticated) {
        setTimeout(() => toast('Login com Google concluído com sucesso!'), 250);
      } else if (err) {
        const map = {
          google_not_configured: 'Login com Google indisponível no momento. Tente entrar com e-mail e senha.',
          google_cancelled: 'Login com Google cancelado.',
          google_state: 'Sessão de autenticação Google expirada ou inválida. Tente novamente.',
          google_failed: 'Não foi possível concluir o login com Google. Tente novamente em instantes.'
        };
        setStatus(Object.hasOwn(map, err) ? map[err] : 'Falha ao autenticar com Google.');
      }
      window.history.replaceState({}, '', window.location.pathname);
    } catch {}
  }

  bindAuthEvents();
  const readyPromise = refreshSession().then((snap) => {
    handleOAuthReturnParams();
    return snap;
  });

  window.ValuationAuth = {
    ready: readyPromise,
    isAuthenticated: () => Boolean(authState.authenticated && authState.user),
    getState: () => ({ ...authState, user: authState.user ? { ...authState.user } : null }),
    refreshSession,
    applyAuthUi,
    goToAuth
  };
})();
