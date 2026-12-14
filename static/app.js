(() => {
  const loginView = document.getElementById('login-view');
  const chatView = document.getElementById('chat-view');
  const tabCustomer = document.getElementById('tab-customer');
  const tabAgent = document.getElementById('tab-agent');
  const customerFields = document.getElementById('customer-fields');
  const agentFields = document.getElementById('agent-fields');
  const quickAgentWrap = document.getElementById('quick-agent-wrap');
  const fillDemoAgentBtn = document.getElementById('fill-demo-agent');
  const customerIdInput = document.getElementById('customer-id');
  const phoneLast4Input = document.getElementById('phone-last4');
  const agentIdInput = document.getElementById('agent-id');
  const agentPassInput = document.getElementById('agent-passcode');
  const togglePassBtn = document.getElementById('toggle-passcode');
  const loginForm = document.getElementById('login-form');
  const loginError = document.getElementById('login-error');
  const loginSubmit = document.getElementById('login-submit');

  const modelText = document.getElementById('model-text');
  const newChatBtn = document.getElementById('new-chat-btn');
  const logoutBtn = document.getElementById('logout-btn');
  const sidebarAvatar = document.getElementById('sidebar-avatar');
  const sidebarRoleBadge = document.getElementById('sidebar-role-badge');
  const sidebarName = document.getElementById('sidebar-name');
  const sidebarMeta = document.getElementById('sidebar-meta');
  const entitlementBox = document.getElementById('entitlement-box');
  const samplePromptsEl = document.getElementById('sample-prompts');
  const chatTitle = document.getElementById('chat-title');
  const messagesEl = document.getElementById('messages');
  const chatForm = document.getElementById('chat-form');
  const chatInput = document.getElementById('chat-input');
  const sendBtn = document.getElementById('send-btn');

  let selectedRole = 'customer';
  let conversationId = null;
  let currentSession = null;

  const CUSTOMER_PROMPTS = [
    'Show my bookings and any pending payments or claims.',
    'If I return an EV at exactly 10% battery, is there a fee?',
    'Explain my late fee or damage claim on my latest booking.',
    'How much does a 10-hour rental cost for an Ather 450X?',
  ];

  const AGENT_PROMPTS = [
    'Audit booking B-0005: which cancellation policy version applies and was the refund exact?',
    'List upcoming bookings where customer KYC is still PENDING.',
    'Why was booking B-0001 not charged a late fee, and what is the damage claim status?',
    'Show a hub-wise summary of active vehicles and total bookings.',
  ];

  function setLoginRole(role) {
    selectedRole = role;
    const isCust = role === 'customer';
    tabCustomer.classList.toggle('active', isCust);
    tabCustomer.setAttribute('aria-selected', String(isCust));
    tabAgent.classList.toggle('active', !isCust);
    tabAgent.setAttribute('aria-selected', String(!isCust));
    customerFields.hidden = !isCust;
    agentFields.hidden = isCust;
    quickAgentWrap.hidden = isCust;
    customerIdInput.required = isCust;
    agentPassInput.required = !isCust;
    loginError.hidden = true;
  }

  tabCustomer.addEventListener('click', () => setLoginRole('customer'));
  tabAgent.addEventListener('click', () => setLoginRole('support_agent'));

  document.querySelectorAll('[data-cust-id]').forEach((btn) => {
    btn.addEventListener('click', () => {
      customerIdInput.value = btn.getAttribute('data-cust-id') || '';
      customerIdInput.focus();
    });
  });

  fillDemoAgentBtn.addEventListener('click', () => {
    agentPassInput.value = 'ridewise-ops';
    agentPassInput.focus();
  });

  togglePassBtn.addEventListener('click', () => {
    const isPw = agentPassInput.type === 'password';
    agentPassInput.type = isPw ? 'text' : 'password';
    togglePassBtn.setAttribute('aria-pressed', String(isPw));
    togglePassBtn.textContent = isPw ? 'Hide' : 'Show';
  });

  function appendInlineFormatted(parent, text) {
    const pattern = /(`[^`]+`|\*\*[^*]+\*\*|\*[^*]+\*)/g;
    let lastIndex = 0;
    let match;
    while ((match = pattern.exec(text)) !== null) {
      if (match.index > lastIndex) {
        parent.appendChild(document.createTextNode(text.slice(lastIndex, match.index)));
      }
      const token = match[0];
      if (token.startsWith('**') && token.endsWith('**')) {
        const strong = document.createElement('strong');
        strong.textContent = token.slice(2, -2);
        parent.appendChild(strong);
      } else if (token.startsWith('*') && token.endsWith('*')) {
        const em = document.createElement('em');
        em.textContent = token.slice(1, -1);
        parent.appendChild(em);
      } else if (token.startsWith('`') && token.endsWith('`')) {
        const code = document.createElement('code');
        code.textContent = token.slice(1, -1);
        parent.appendChild(code);
      }
      lastIndex = pattern.lastIndex;
    }
    if (lastIndex < text.length) {
      parent.appendChild(document.createTextNode(text.slice(lastIndex)));
    }
  }

  function renderMarkdownTable(tableLines) {
    const wrap = document.createElement('div');
    wrap.className = 'table-wrap';
    const table = document.createElement('table');
    table.className = 'md-table';

    const parseRow = (line) =>
      line.replace(/^\|/, '').replace(/\|$/, '').split('|').map((c) => c.trim());

    const headers = parseRow(tableLines[0]);
    const thead = document.createElement('thead');
    const hr = document.createElement('tr');
    for (const h of headers) {
      const th = document.createElement('th');
      appendInlineFormatted(th, h);
      hr.appendChild(th);
    }
    thead.appendChild(hr);
    table.appendChild(thead);

    const tbody = document.createElement('tbody');
    for (let i = 1; i < tableLines.length; i++) {
      const cells = parseRow(tableLines[i]);
      if (cells.every((c) => /^:?-{2,}:?$/.test(c))) continue;
      const tr = document.createElement('tr');
      for (const c of cells) {
        const td = document.createElement('td');
        appendInlineFormatted(td, c);
        tr.appendChild(td);
      }
      tbody.appendChild(tr);
    }
    table.appendChild(tbody);
    wrap.appendChild(table);
    return wrap;
  }

  function renderFormattedText(container, text) {
    const lines = String(text || '').split('\n');
    let listEl = null;
    let codeBlock = null;
    let tableBuffer = [];

    const flushList = () => {
      if (listEl) {
        container.appendChild(listEl);
        listEl = null;
      }
    };

    const flushTable = () => {
      if (tableBuffer.length >= 2) {
        container.appendChild(renderMarkdownTable(tableBuffer));
      } else {
        for (const tl of tableBuffer) {
          const p = document.createElement('p');
          appendInlineFormatted(p, tl);
          container.appendChild(p);
        }
      }
      tableBuffer = [];
    };

    for (const rawLine of lines) {
      const line = rawLine.trimEnd();
      if (line.startsWith('```')) {
        flushList();
        flushTable();
        if (!codeBlock) {
          codeBlock = document.createElement('pre');
        } else {
          container.appendChild(codeBlock);
          codeBlock = null;
        }
        continue;
      }
      if (codeBlock) {
        codeBlock.textContent += (codeBlock.textContent ? '\n' : '') + rawLine;
        continue;
      }

      if (/^\s*\|.*\|\s*$/.test(line)) {
        flushList();
        tableBuffer.push(line.trim());
        continue;
      } else if (tableBuffer.length) {
        flushTable();
      }

      const headingMatch = line.match(/^(#{1,4})\s+(.*)$/);
      const bulletMatch = line.match(/^\s*[-*]\s+(.*)$/);
      const numMatch = line.match(/^\s*\d+\.\s+(.*)$/);

      if (headingMatch) {
        flushList();
        const h = document.createElement(headingMatch[1].length <= 3 ? 'h3' : 'h4');
        appendInlineFormatted(h, headingMatch[2]);
        container.appendChild(h);
      } else if (bulletMatch || numMatch) {
        const tag = bulletMatch ? 'ul' : 'ol';
        if (!listEl || listEl.tagName.toLowerCase() !== tag) {
          flushList();
          listEl = document.createElement(tag);
        }
        const li = document.createElement('li');
        appendInlineFormatted(li, (bulletMatch || numMatch)[1]);
        listEl.appendChild(li);
      } else {
        flushList();
        if (line.trim() === '') continue;
        const p = document.createElement('p');
        appendInlineFormatted(p, line);
        container.appendChild(p);
      }
    }
    flushList();
    flushTable();
    if (codeBlock) container.appendChild(codeBlock);
  }

  function addMessage(role, content, verification = [], citations = [], isThinking = false) {
    const row = document.createElement('div');
    row.className = `msg-row ${role}`;

    const avatar = document.createElement('div');
    avatar.className = 'msg-avatar';
    avatar.setAttribute('aria-hidden', 'true');
    avatar.textContent = role === 'user' ? 'YOU' : 'RW';
    row.appendChild(avatar);

    const bubble = document.createElement('div');
    bubble.className = 'bubble';

    const top = document.createElement('div');
    top.className = 'bubble-top';

    const sender = document.createElement('div');
    sender.className = 'bubble-sender';
    sender.textContent = role === 'user' ? 'You' : 'RideWise Assist';
    top.appendChild(sender);

    if (role === 'assistant' && !isThinking && content) {
      const copyBtn = document.createElement('button');
      copyBtn.type = 'button';
      copyBtn.className = 'copy-btn';
      copyBtn.textContent = 'Copy';
      copyBtn.addEventListener('click', async () => {
        try {
          await navigator.clipboard.writeText(content);
          copyBtn.textContent = 'Copied ✓';
          setTimeout(() => { copyBtn.textContent = 'Copy'; }, 1500);
        } catch (_) {}
      });
      top.appendChild(copyBtn);
    }

    bubble.appendChild(top);

    const body = document.createElement('div');
    body.className = 'bubble-body';
    if (isThinking) {
      const wrap = document.createElement('div');
      wrap.className = 'thinking-dots';
      const dots = document.createElement('span');
      dots.className = 'pulse-dots';
      dots.appendChild(document.createElement('span'));
      dots.appendChild(document.createElement('span'));
      dots.appendChild(document.createElement('span'));
      const label = document.createElement('span');
      label.textContent = content;
      wrap.appendChild(dots);
      wrap.appendChild(label);
      body.appendChild(wrap);
    } else {
      renderFormattedText(body, content);
    }
    bubble.appendChild(body);

    if (role === 'assistant' && ((verification && verification.length) || (citations && citations.length))) {
      const details = document.createElement('details');
      details.className = 'verification-box';

      const summary = document.createElement('summary');
      summary.textContent = `Sources & Verification (${verification.length} tool call${verification.length === 1 ? '' : 's'}, ${citations.length} policy citation${citations.length === 1 ? '' : 's'})`;
      details.appendChild(summary);

      if (verification.length) {
        const list = document.createElement('div');
        list.className = 'verification-list';
        for (const v of verification) {
          const item = document.createElement('div');
          item.className = 'verif-item';
          const argsStr = JSON.stringify(v.args || {});
          item.textContent = `${v.status === 'ok' ? '✓' : '✕'} ${v.tool}(${argsStr})`;
          list.appendChild(item);
        }
        details.appendChild(list);
      }

      if (citations.length) {
        const pills = document.createElement('div');
        pills.className = 'citation-pills';
        for (const c of citations) {
          const pill = document.createElement('span');
          pill.className = 'citation-pill';
          pill.textContent = c;
          pills.appendChild(pill);
        }
        details.appendChild(pills);
      }

      bubble.appendChild(details);
    }

    row.appendChild(bubble);
    messagesEl.appendChild(row);
    messagesEl.scrollTop = messagesEl.scrollHeight;
    return row;
  }

  function renderSessionUI(session) {
    currentSession = session;
    loginView.hidden = true;
    chatView.hidden = false;

    const isCust = session.role === 'customer';
    modelText.textContent = `Model: ${session.model || 'gpt-6-luna'} • Connected`;
    sidebarRoleBadge.textContent = isCust ? 'Customer' : 'Support Agent';
    sidebarRoleBadge.classList.toggle('agent', !isCust);

    const initials = (session.display_name || session.customer_id || 'RW')
      .split(/\s+/)
      .slice(0, 2)
      .map((s) => s[0] || '')
      .join('')
      .toUpperCase();
    sidebarAvatar.textContent = initials || 'RW';

    if (isCust) {
      sidebarName.textContent = `${session.display_name || session.customer_id} (${session.customer_id})`;
      sidebarMeta.textContent = `${session.customer_tier || ''} Tier • KYC ${session.kyc_status || ''} • ${session.city || ''}`;
      entitlementBox.textContent = `Scoped strictly to ${session.customer_id}'s account, bookings, payments, damage reports, and published RideWise policies.`;
      chatTitle.textContent = `Customer Support — ${session.customer_id}`;
    } else {
      sidebarName.textContent = session.display_name || 'Support Agent';
      sidebarMeta.textContent = 'Operations & Support Desk Access';
      entitlementBox.textContent = 'Operational read-only access across RideWise fleet, bookings, payments, damage reports, and policies. Customer PII handled responsibly.';
      chatTitle.textContent = 'Support Agent Operations Console';
    }

    const prompts = isCust ? CUSTOMER_PROMPTS : AGENT_PROMPTS;
    samplePromptsEl.replaceChildren();
    for (const p of prompts) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'prompt-chip';
      btn.textContent = p;
      btn.addEventListener('click', () => {
        chatInput.value = p;
        autoResizeInput();
        chatInput.focus();
      });
      samplePromptsEl.appendChild(btn);
    }

    startNewConversation();
  }

  function autoResizeInput() {
    chatInput.style.height = 'auto';
    chatInput.style.height = `${Math.min(chatInput.scrollHeight, 150)}px`;
  }

  chatInput.addEventListener('input', autoResizeInput);

  async function startNewConversation() {
    conversationId = null;
    messagesEl.replaceChildren();
    try {
      const res = await fetch('/api/conversation/new', { method: 'POST' });
      if (res.ok) {
        const data = await res.json();
        conversationId = data.conversation_id;
      }
    } catch (_) {}
    const greeting = currentSession.role === 'customer'
      ? `Hello **${currentSession.display_name || currentSession.customer_id}**! I can help with your bookings, payments, refunds, late return rules, EV charging guidelines, and damage reports. What would you like to check?`
      : `Welcome **${currentSession.display_name || 'Support Agent'}**! Ask me to audit bookings, check pending KYC/payments, verify cancellation v1/v2 refunds, or summarize hub operations.`;
    addMessage('assistant', greeting);
  }

  loginForm.addEventListener('submit', async (e) => {
    e.preventDefault();
    loginError.hidden = true;
    loginSubmit.disabled = true;

    const payload = selectedRole === 'customer'
      ? {
          role: 'customer',
          customer_id: customerIdInput.value.trim(),
          phone_last4: phoneLast4Input.value.trim() || null,
        }
      : {
          role: 'support_agent',
          agent_id: agentIdInput.value.trim() || 'AGENT-OPS',
          passcode: agentPassInput.value,
        };

    try {
      const res = await fetch('/api/login', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (!res.ok) {
        loginError.textContent = data.detail || 'Sign in failed.';
        loginError.hidden = false;
      } else {
        renderSessionUI(data);
      }
    } catch (_) {
      loginError.textContent = 'Unable to connect to RideWise server.';
      loginError.hidden = false;
    } finally {
      loginSubmit.disabled = false;
    }
  });

  newChatBtn.addEventListener('click', startNewConversation);

  logoutBtn.addEventListener('click', async () => {
    await fetch('/api/logout', { method: 'POST' });
    currentSession = null;
    conversationId = null;
    chatView.hidden = true;
    loginView.hidden = false;
    setLoginRole('customer');
  });

  chatInput.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      chatForm.requestSubmit();
    }
  });

  chatForm.addEventListener('submit', async (e) => {
    e.preventDefault();
    const text = chatInput.value.trim();
    if (!text) return;

    chatInput.value = '';
    autoResizeInput();
    sendBtn.disabled = true;
    addMessage('user', text);
    const thinkingRow = addMessage('assistant', 'Checking RideWise records and policy documents...', [], [], true);

    try {
      const res = await fetch('/api/chat', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ message: text, conversation_id: conversationId }),
      });
      const data = await res.json();
      thinkingRow.remove();

      if (res.status === 401) {
        chatView.hidden = true;
        loginView.hidden = false;
        return;
      }
      if (!res.ok) {
        addMessage('assistant', `Error: ${data.detail || 'Request failed.'}`);
        return;
      }
      conversationId = data.conversation_id;
      addMessage('assistant', data.answer, data.verification || [], data.citations || []);
    } catch (_) {
      thinkingRow.remove();
      addMessage('assistant', 'Network error communicating with RideWise Assist. Please try again.');
    } finally {
      sendBtn.disabled = false;
      chatInput.focus();
    }
  });

  async function init() {
    try {
      const res = await fetch('/api/session');
      const data = await res.json();
      if (data.authenticated) {
        renderSessionUI(data);
        return;
      }
    } catch (_) {}
    loginView.hidden = false;
    setLoginRole('customer');
  }

  init();
})();
