import React, { useEffect, useMemo, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import {
  Activity, ArrowDownToLine, ArrowLeftRight, Banknote, Boxes,
  BriefcaseBusiness, CalendarCheck, ChartColumn, Check, ChevronDown,
  CircleDollarSign, ClipboardList, Clock, Command, Database,
  FileText, History, Landmark, LayoutDashboard, LogOut, Menu,
  PackageCheck, Plus, Printer, ReceiptText, Scale, Search, Settings2,
  ShieldCheck, TriangleAlert, UserPlus, Users, Warehouse, Wallet, X
} from 'lucide-react';
import './styles.css';

const amount = new Intl.NumberFormat('en-KE', {
  minimumFractionDigits: 2,
  maximumFractionDigits: 2
});
const currency = { format: (value) => `KSh\u00A0${amount.format(Number(value))}` };
const formatQty = (value) => {
  const number = Number(value || 0);
  return Number.isFinite(number) ? String(Number(number.toFixed(3))) : '0';
};
const plural = (count, singular, pluralForm) => `${count} ${Number(count) === 1 ? singular : pluralForm || `${singular}s`}`;

async function readJson(response, url) {
  try {
    return await response.json();
  } catch {
    const contentType = response.headers.get('content-type') || 'unknown content type';
    throw new Error(`${url} returned invalid JSON (HTTP ${response.status}, ${contentType}).`);
  }
}

async function getJson(url) {
  const response = await fetch(url, { credentials: 'same-origin' });
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    const error = new Error(response.status === 401 ? 'Please sign in.' : 'Unable to load application data.');
    error.body = body;
    throw error;
  }
  return readJson(response, url);
}

function confirmDialog({ title = 'Are you sure?', message = '', confirmLabel = 'Confirm', destructive = false } = {}) {
  return new Promise((resolve) => {
    window.dispatchEvent(new CustomEvent('tgc-confirm-request', {
      detail: { title, message, confirmLabel, destructive, resolve }
    }));
  });
}

async function confirmAndSubmit(event, submit, options, afterSuccess) {
  event.preventDefault();
  const form = event.currentTarget;
  if (!(await confirmDialog(options))) return;
  const saved = await submit({ currentTarget: form, preventDefault() {} });
  if (saved && afterSuccess) afterSuccess();
}

function usePath() {
  const [path, setPath] = useState(`${window.location.pathname}${window.location.search}`);
  useEffect(() => {
    const update = () => setPath(`${window.location.pathname}${window.location.search}`);
    const handleGetForm = (event) => {
      const form = event.target;
      const method = (form.getAttribute('method') || 'get').toUpperCase();
      if (!(form instanceof HTMLFormElement) || method !== 'GET') return;
      if ((form.getAttribute('target') || '_self') !== '_self') return;

      const destination = new URL(form.getAttribute('action') || window.location.href);
      if (destination.origin !== window.location.origin) return;

      event.preventDefault();
      const query = new URLSearchParams(new FormData(form)).toString();
      const nextPath = `${destination.pathname}${query ? `?${query}` : ''}`;
      window.history.pushState({}, '', nextPath);
      setPath(nextPath);
    };
    window.addEventListener('popstate', update);
    document.addEventListener('submit', handleGetForm);
    return () => {
      window.removeEventListener('popstate', update);
      document.removeEventListener('submit', handleGetForm);
    };
  }, []);
  return [path, (next) => {
    window.history.pushState({}, '', next);
    setPath(next);
  }];
}

function App() {
  const [path, navigate] = usePath();
  const injectedIdentity = window.__TGC_IDENTITY__;
  const [identity, setIdentity] = useState(injectedIdentity ?? undefined);
  const [summary, setSummary] = useState(null);
  const [inventory, setInventory] = useState(null);
  const [portal, setPortal] = useState(null);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [confirmRequest, setConfirmRequest] = useState(null);
  const [bootstrapRequired, setBootstrapRequired] = useState(Boolean(injectedIdentity?.bootstrap_required));

  useEffect(() => {
    const onConfirmRequest = (event) => setConfirmRequest(event.detail);
    window.addEventListener('tgc-confirm-request', onConfirmRequest);
    return () => window.removeEventListener('tgc-confirm-request', onConfirmRequest);
  }, []);

  const resolveConfirmation = (confirmed) => {
    confirmRequest?.resolve(confirmed);
    setConfirmRequest(null);
  };

  const refresh = async () => {
    try {
      const state = await getJson('/api/bootstrap');
      setIdentity(state);
      setSummary(state);
      const lastMessage = state.messages?.[state.messages.length - 1];
      if (lastMessage?.category === 'error') {
        setError(lastMessage.message);
        setNotice('');
      } else {
        setError('');
        if (lastMessage) setNotice(lastMessage.message);
      }
    } catch (loadError) {
      setIdentity(null);
      setError(loadError.message === 'Please sign in.' ? '' : loadError.message);
      setBootstrapRequired(Boolean(loadError.body?.bootstrap_required));
    }
  };

  useEffect(() => { refresh(); }, []);

  useEffect(() => {
    if (!identity?.authenticated) return;
    getJson('/api/inventory')
      .then(setInventory)
      .catch(() => undefined);
  }, [identity?.authenticated]);

  useEffect(() => {
    let cancelled = false;
    const pagePath = new URL(path, window.location.origin).pathname;
    if (identity?.authenticated && (pagePath === '/inventory' || pagePath === '/')) {
      getJson('/api/inventory')
        .then(setInventory)
        .catch((loadError) => setError(loadError.message));
    }
    if (!identity?.authenticated) return;
    const portalMatch = {
      '/billing': 'billing',
      '/expenses': 'expenses',
      '/transfers': 'transfers',
      '/admin': 'admin',
      '/manage_services': 'admin',
      '/procurement_analytics': 'procurement-analytics',
      '/fixed_assets': 'fixed-assets',
      '/recovery_receivables': 'recovery-receivables',
      '/hr/attendance': 'attendance',
      '/hr/report': 'hr-report',
      '/analytics': 'sales-analytics',
      '/shift_report': 'shift-report',
      '/mpesa-reconciliation': 'mpesa-reconciliation',
      '/audit-log': 'audit-log'
    };
    let url = portalMatch[pagePath] ? `/api/portal/${portalMatch[pagePath]}` : '';
    const query = new URLSearchParams(new URL(path, window.location.origin).search);
    if (pagePath === '/hr/attendance' || pagePath === '/hr/report' || pagePath === '/expenses' || pagePath === '/analytics' || pagePath === '/shift_report' || pagePath === '/audit-log' || pagePath === '/mpesa-reconciliation') {
      if (query.size) url += `?${query.toString()}`;
    }
    const staffMatch = pagePath.match(/^\/hr\/staff\/([^/]+)$/);
    if (staffMatch) {
      url = `/api/portal/staff?id=${encodeURIComponent(staffMatch[1])}`;
      if (query.size) url += `&${query.toString()}`;
    }
    if (url) {
      getJson(url)
        .then((result) => { if (!cancelled) setPortal(result); })
        .catch((loadError) => { if (!cancelled) setError(loadError.message); });
    }
    return () => { cancelled = true; };
  }, [identity, path]);

  useEffect(() => {
    if (!notice) return undefined;
    const timeout = window.setTimeout(() => setNotice(''), 5000);
    return () => window.clearTimeout(timeout);
  }, [notice]);

  const login = async (event) => {
    event.preventDefault();
    const fields = new FormData(event.currentTarget);
    setError('');
    try {
      const response = await fetch('/login', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        credentials: 'same-origin',
        body: JSON.stringify(Object.fromEntries(fields.entries()))
      });
      const result = await readJson(response, '/login');
      if (!response.ok) throw new Error(result.error || 'Unable to sign in.');
      setIdentity(result);
      setSummary(null);
      navigate('/');
      await refresh();
    } catch (loginError) {
      setError(loginError.message);
    }
  };

  const signOut = async () => {
    await fetch('/logout', { credentials: 'same-origin' });
    setIdentity(null);
    setSummary(null);
    setInventory(null);
    setPortal(null);
    navigate('/login');
  };

  const submitForm = async (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    const endpoint = form.getAttribute('action') || window.location.pathname;
    const data = new FormData(form);
    const submitButtons = [...form.querySelectorAll('button')];
    submitButtons.forEach((button) => { button.disabled = true; });
    form.classList.add('is-submitting');
    try {
      const response = await fetch(endpoint, {
        method: (form.getAttribute('method') || 'post').toUpperCase(),
        body: data,
        credentials: 'same-origin'
      });
      if (!response.ok) throw new Error('The request could not be completed.');
      if (response.redirected) {
        const redirectedPath = new URL(response.url).pathname;
        if (redirectedPath.startsWith('/invoice/')) {
          try { window.sessionStorage.removeItem('tgc_billing_draft'); } catch (storageError) { /* ignore */ }
          window.location.assign(redirectedPath);
          return true;
        }
        if (isReactPath(redirectedPath)) {
          navigate(`${redirectedPath}${new URL(response.url).search}`);
          setPortal(null);
        }
      }
      setNotice('Saved.');
      await refresh();
      if (['/inventory', '/'].includes(window.location.pathname)) {
        setInventory(await getJson('/api/inventory'));
      }
      if (window.location.pathname.startsWith('/api/')) return true;
      const currentPath = window.location.pathname;
      const portalPages = {
        '/billing': 'billing',
        '/expenses': 'expenses',
        '/transfers': 'transfers',
        '/admin': 'admin',
        '/manage_services': 'admin',
        '/procurement_analytics': 'procurement-analytics',
        '/hr/attendance': 'attendance',
        '/hr/report': 'hr-report',
        '/analytics': 'sales-analytics',
        '/shift_report': 'shift-report',
        '/fixed_assets': 'fixed-assets',
        '/recovery_receivables': 'recovery-receivables',
        '/mpesa-reconciliation': 'mpesa-reconciliation',
        '/audit-log': 'audit-log'
      };
      if (portalPages[currentPath]) {
        const query = window.location.search;
        setPortal(await getJson(`/api/portal/${portalPages[currentPath]}${query}`));
      }
      if (currentPath.startsWith('/hr/staff/') && currentPath !== '/hr/staff/add') {
        const staffId = currentPath.split('/').at(-1);
        const query = new URLSearchParams(window.location.search);
        query.set('id', staffId);
        setPortal(await getJson(`/api/portal/staff?${query}`));
      }
      return true;
    } catch (formError) {
      setError(formError.message);
      return false;
    } finally {
      form.classList.remove('is-submitting');
      submitButtons.forEach((button) => { button.disabled = false; });
    }
  };

  if (identity === undefined) return <div className="loading">Loading Thika Gymkhana…</div>;
  if (!identity?.authenticated) return <Login onSubmit={login} error={error} bootstrapRequired={bootstrapRequired} />;

  const currentPath = new URL(path, window.location.origin).pathname;
  const isInventory = currentPath === '/inventory';
  const inventoryView = new URLSearchParams(new URL(path, window.location.origin).search).get('view');
  const nav = (next) => {
    const destination = new URL(next, window.location.origin);
    const nextPath = `${destination.pathname}${destination.search}`;
    const activePath = `${window.location.pathname}${window.location.search}`;
    if (nextPath !== activePath) {
      navigate(nextPath);
      setPortal(null);
    }
    setSidebarOpen(false);
  };
  return (
    <div className="app-shell club-theme">
      <Sidebar
        open={sidebarOpen}
        onClose={() => setSidebarOpen(false)}
        active={currentPath}
        role={identity.role}
        navigate={nav}
        onLogout={signOut}
        counts={{
          lowStock: summary?.inventory?.low_stock_count || 0,
          pendingRequisitions: summary?.inventory?.pending_requisitions || 0
        }}
      />
      {sidebarOpen && <button className="scrim" onClick={() => setSidebarOpen(false)} aria-label="Close navigation" />}
      <main className={`workspace club-workspace ${isInventory ? 'inventory-workspace' : ''}`}>
        <div className="topbar">
          <button className="icon-button mobile-menu" onClick={() => setSidebarOpen(true)} aria-label="Open navigation"><Menu size={20} /></button>
          <GlobalSearch role={identity.role} navigate={nav} inventoryItems={inventory?.items || []} />
          <QuickCreate navigate={nav} />
          <p className="topbar-date">{new Date().toLocaleDateString('en-GB', { weekday: 'long', day: 'numeric', month: 'long', year: 'numeric' })}</p>
          <details className="user-menu">
            <summary aria-label="Account menu">
              <span className="avatar">{(identity.display_name || identity.user || 'U').slice(0, 1).toUpperCase()}</span>
              <span className="user-menu-copy"><strong>{identity.display_name || identity.user}</strong><small>{identity.role === 'admin' ? 'Administrator' : 'Cashier / Front desk'}</small></span>
              <ChevronDown size={15} />
            </summary>
            <div className="user-menu-panel">
              <div><strong>{identity.display_name || identity.user}</strong><small>{identity.user} · {identity.role}</small></div>
              <button type="button" onClick={signOut}><LogOut size={15} /> Log out</button>
            </div>
          </details>
        </div>
        {error && <div className="alert alert-error" role="alert">{error}<button onClick={() => setError('')} aria-label="Dismiss"><X size={16} /></button></div>}
        {notice && <div className="alert alert-success" role="status">{notice}<button onClick={() => setNotice('')} aria-label="Dismiss"><X size={16} /></button></div>}
        <div className="page-transition">
          {isInventory
            ? <InventoryPage data={inventory} role={identity.role} onSubmit={submitForm} view={inventoryView} />
            : <PortalRouter path={currentPath} portal={portal} summary={summary} role={identity.role} user={identity.user} navigate={nav} onSubmit={submitForm} />}
        </div>
      </main>
      <nav className="mobile-nav" aria-label="Primary">
        <a href="/" className={currentPath === '/' ? 'mobile-nav-active' : ''} onClick={(event) => { event.preventDefault(); nav('/'); }}><LayoutDashboard size={19} /><span>Overview</span></a>
        <a href="/billing" className={currentPath === '/billing' ? 'mobile-nav-active' : ''} onClick={(event) => { event.preventDefault(); nav('/billing'); }}><ReceiptText size={19} /><span>Bill</span></a>
        <a href="/inventory" className={currentPath === '/inventory' ? 'mobile-nav-active' : ''} onClick={(event) => { event.preventDefault(); nav('/inventory'); }}><Warehouse size={19} /><span>Store</span></a>
        <a href="/hr/attendance" className={currentPath === '/hr/attendance' ? 'mobile-nav-active' : ''} onClick={(event) => { event.preventDefault(); nav('/hr/attendance'); }}><CalendarCheck size={19} /><span>Attendance</span></a>
        <button type="button" onClick={() => setSidebarOpen(true)}><Menu size={19} /><span>More</span></button>
      </nav>
      {confirmRequest && <ConfirmDialog request={confirmRequest} onResolve={resolveConfirmation} />}
    </div>
  );
}

function GlobalSearch({ role, navigate, inventoryItems }) {
  const [query, setQuery] = useState('');
  const [open, setOpen] = useState(false);
  const [billResults, setBillResults] = useState([]);
  const inputRef = useRef(null);

  useEffect(() => {
    const onShortcut = (event) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
        event.preventDefault();
        inputRef.current?.focus();
        inputRef.current?.select();
      }
    };
    window.addEventListener('keydown', onShortcut);
    return () => window.removeEventListener('keydown', onShortcut);
  }, []);

  useEffect(() => {
    const term = query.trim();
    if (term.length < 2) {
      setBillResults([]);
      return undefined;
    }
    let cancelled = false;
    const timer = window.setTimeout(() => {
      getJson(`/api/portal/bills?q=${encodeURIComponent(term)}&page=1`)
        .then((payload) => { if (!cancelled) setBillResults(payload.bills || []); })
        .catch(() => { if (!cancelled) setBillResults([]); });
    }, 220);
    return () => { cancelled = true; window.clearTimeout(timer); };
  }, [query]);

  const pages = [
    { label: 'Overview', detail: 'Dashboard and today’s work', href: '/' },
    { label: 'Guest billing', detail: 'Create a new guest bill', href: '/billing' },
    { label: 'Bill search', detail: 'Find and open guest bills', href: '/bills' },
    { label: 'Inventory', detail: 'Stock, requests, assets, and activity', href: '/inventory' },
    { label: 'Asset transfers', detail: 'Issue and reconcile durable assets', href: '/transfers' },
    { label: 'Fixed assets', detail: 'Asset register and depreciation', href: '/fixed_assets' },
    { label: 'Procurement', detail: 'Purchase documents and suppliers', href: '/expenses' },
    { label: 'Reports', detail: 'Sales, collections, and analytics', href: '/analytics' },
    { label: 'Recovery receivables', detail: 'Damage and loss balances', href: '/recovery_receivables' },
    { label: 'Staff attendance', detail: 'Monthly and daily registers', href: '/hr/attendance' },
    { label: 'Staff & payroll reports', detail: 'Attendance summaries and exports', href: '/hr/report' },
    ...(role === 'admin' ? [
      { label: 'M-Pesa reconciliation', detail: 'Match statement lines to bills', href: '/mpesa-reconciliation' },
      { label: 'Users', detail: 'Accounts, roles, and passwords', href: '/admin' },
      { label: 'Service pricing', detail: 'Billing rates and M-Pesa accounts', href: '/manage_services' },
      { label: 'Audit trail', detail: 'Financial and stock control history', href: '/audit-log' }
    ] : [])
  ];
  const term = query.trim().toLowerCase();
  const pageResults = term
    ? pages.filter((page) => `${page.label} ${page.detail}`.toLowerCase().includes(term))
    : [];
  const stockResults = term
    ? (inventoryItems || []).filter((item) => `${item.name} ${item.category} ${item.subcategory || ''}`.toLowerCase().includes(term)).slice(0, 5)
    : [];
  const results = [
    ...pageResults.map((page) => ({ ...page, type: 'Page', run: () => navigate(page.href) })),
    ...billResults.slice(0, 6).map((bill) => ({
      label: `Bill ${bill.id}`,
      detail: `${bill.customer_name} · ${currency.format(Number(bill.amount))} · ${bill.status}`,
      type: 'Bill',
      run: () => { window.location.assign(`/invoice/${bill.id}`); }
    })),
    ...stockResults.map((item) => ({
      label: item.name,
      detail: `${item.category} · ${item.current_stock} ${item.unit_of_measure}`,
      type: 'Stock',
      run: () => navigate(`/inventory?item=${item.id}`)
    }))
  ];

  const choose = (result) => {
    setOpen(false);
    setQuery('');
    result.run();
  };

  return <div className="global-search" onBlur={(event) => { if (!event.currentTarget.contains(event.relatedTarget)) setOpen(false); }}>
    <Search size={16} />
    <input
      ref={inputRef}
      value={query}
      onChange={(event) => { setQuery(event.target.value); setOpen(true); }}
      onFocus={() => setOpen(true)}
      onKeyDown={(event) => {
        if (event.key === 'Escape') setOpen(false);
        if (event.key === 'Enter' && results[0]) { event.preventDefault(); choose(results[0]); }
      }}
      placeholder="Search bills, stock, or pages…"
      aria-label="Global search"
    />
    <kbd><Command size={11} />K</kbd>
    {open && query.trim() && <div className="global-search-results" role="listbox" aria-label="Search results">
      {results.length ? results.map((result, index) => <button key={`${result.type}-${result.label}-${index}`} type="button" role="option" aria-selected={index === 0} onMouseDown={(event) => { event.preventDefault(); choose(result); }}>
        <span className="search-result-type">{result.type}</span>
        <span><strong>{result.label}</strong><small>{result.detail}</small></span>
      </button>) : <p>No matches for “{query.trim()}”.</p>}
    </div>}
  </div>;
}

function QuickCreate({ navigate }) {
  const actions = [
    { label: 'New guest bill', detail: 'Front desk billing', href: '/billing', icon: ReceiptText },
    { label: 'New purchase document', detail: 'Procurement', href: '/expenses?view=new', icon: FileText },
    { label: 'New store requisition', detail: 'Inventory requests', href: '/inventory?view=requests', icon: ClipboardList },
    { label: 'Add staff member', detail: 'People records', href: '/hr/staff/add', icon: UserPlus }
  ];
  return <details className="quick-create">
    <summary className="primary-button"><Plus size={16} /> Create <ChevronDown size={14} /></summary>
    <div className="quick-create-panel">
      {actions.map(({ label, detail, href, icon: Icon }) => <button key={href} type="button" onClick={(event) => { navigate(href); event.currentTarget.closest('details').open = false; }}><Icon size={17} /><span><strong>{label}</strong><small>{detail}</small></span></button>)}
    </div>
  </details>;
}

function Sidebar({ open, onClose, active, navigate, onLogout, role, counts = {} }) {
  const groups = [
    { title: 'Workspace', links: [
      { id: '/', label: 'Overview', href: '/', icon: LayoutDashboard },
      { id: '/billing', label: 'Guest billing', href: '/billing', icon: ReceiptText },
      { id: '/bills', label: 'Bills', href: '/bills', icon: Search }
    ] },
    { title: 'Store', links: [
      { id: '/inventory', label: 'Inventory', href: '/inventory', icon: Warehouse, badge: counts.lowStock, activeFor: ['/inventory/import'] },
      { id: '/transfers', label: 'Asset transfers', href: '/transfers', icon: ArrowLeftRight },
      { id: '/fixed_assets', label: 'Fixed assets', href: '/fixed_assets', icon: BriefcaseBusiness }
    ] },
    { title: 'Finance', links: [
      { id: '/expenses', label: 'Procurement', href: '/expenses', icon: FileText },
      { id: '/analytics', label: 'Reports', href: '/analytics', icon: ChartColumn, activeFor: ['/procurement_analytics', '/shift_report'] },
      { id: '/recovery_receivables', label: 'Recovery receivables', href: '/recovery_receivables', icon: Scale },
      ...(role === 'admin' ? [
        { id: '/mpesa-reconciliation', label: 'M-Pesa reconciliation', href: '/mpesa-reconciliation', icon: Landmark }
      ] : [])
    ] },
    { title: 'People', links: [
      { id: '/hr/attendance', label: 'Attendance', href: '/hr/attendance', icon: CalendarCheck },
      { id: '/hr/report', label: 'Staff & payroll', href: '/hr/report', icon: Users, activeFor: ['/hr/staff/add'] }
    ] },
    ...(role === 'admin' ? [
      { title: 'Settings', collapsible: true, links: [
        { id: '/admin', label: 'Users', href: '/admin', icon: Users },
        { id: '/manage_services', label: 'Service pricing', href: '/manage_services', icon: Settings2 },
        { id: '/admin/legacy-bills', label: 'Legacy bills & imports', href: '/admin/legacy-bills', icon: Database },
        { id: '/audit-log', label: 'Audit trail', href: '/audit-log', icon: History }
      ] }
    ] : [])
  ];
  const isActive = (link) => link.id === active || (link.activeFor || []).includes(active) || (link.id === '/hr/report' && active.startsWith('/hr/staff/'));
  const renderLink = (link) => {
    const { id, label, href, icon: Icon, badge } = link;
    const current = isActive(link);
    return <a
      key={id}
      href={href}
      className={`nav-link ${current ? 'nav-active' : ''}`}
      aria-current={current ? 'page' : undefined}
      onClick={(event) => {
        event.preventDefault();
        navigate(href);
        onClose();
      }}
    ><Icon size={17} /><span>{label}</span>{badge > 0 && <span className="nav-badge" title={`${badge} low-stock items`}>{badge > 99 ? '99+' : badge}</span>}</a>;
  };
  return (
    <aside className={`sidebar ${open ? 'sidebar-open' : ''}`} aria-label="Main navigation">
      <div className="brand"><img className="brand-logo" src="/static/gymkhana-logo.jpeg" alt="Thika Gymkhana Club" /><div><strong>Thika Gymkhana</strong><small>Club operations</small></div></div>
      {groups.map((group) => group.collapsible ? (
        <details key={group.title} className="side-group" open={group.links.some(isActive)}>
          <summary className="side-label side-label-button">{group.title}<ChevronDown size={14} /></summary>
          <nav aria-label={group.title}>{group.links.map(renderLink)}</nav>
        </details>
      ) : <nav key={group.title} aria-label={group.title}>
        <div className="side-label">{group.title}</div>
        {group.links.map(renderLink)}
      </nav>)}
      <div className="sidebar-bottom">
        <button className="nav-link logout-link" onClick={onLogout}><LogOut size={17} /><span>Log out</span></button>
      </div>
    </aside>
  );
}

function isReactPath(path) {
  return ['/', '/billing', '/bills', '/inventory', '/inventory/import', '/expenses', '/transfers', '/admin',
    '/manage_services', '/admin/legacy-bills', '/procurement_analytics', '/fixed_assets',
    '/recovery_receivables',
    '/hr/attendance', '/hr/staff/add', '/hr/report', '/analytics',
    '/shift_report', '/mpesa-reconciliation', '/audit-log'].includes(path) ||
    /^\/hr\/staff\/[^/]+$/.test(path);
}

function Overview({ summary, navigate, onSubmit }) {
  const transactions = summary?.transactions || [];
  const pendingBills = transactions.filter((transaction) => transaction.status === 'Pending');
  const pendingAmount = pendingBills.reduce((sum, transaction) => sum + Number(transaction.amount || 0), 0);
  const tasks = [
    pendingBills.length ? { icon: Wallet, title: 'Confirm pending payments', detail: `${plural(pendingBills.length, 'bill')} awaiting payment · ${currency.format(pendingAmount)}`, href: '/bills?status=Pending', action: 'Review bills' } : null,
    (summary?.inventory?.pending_requisitions || 0) > 0 ? { icon: ClipboardList, title: 'Review store requisitions', detail: `${summary.inventory.pending_requisitions} awaiting approval or issue`, href: '/inventory?view=requests', action: 'Review requests' } : null,
    (summary?.inventory?.low_stock_count || 0) > 0 ? { icon: TriangleAlert, title: 'Replenish low stock', detail: `${summary.inventory.low_stock_count} items at or below reorder level`, href: '/inventory?view=reorder', action: 'Open reorder list' } : null,
    (summary?.inventory?.active_assets || 0) > 0 ? { icon: PackageCheck, title: 'Assets currently out', detail: `${summary.inventory.active_assets} units assigned to staff or departments`, href: '/inventory?view=assets', action: 'View assets' } : null,
    { icon: CalendarCheck, title: 'Staff attendance', detail: summary?.staff_count ? `${summary.staff_count} staff records` : 'Open the monthly register', href: '/hr/attendance', action: 'Open register' },
    { icon: ChartColumn, title: 'Today’s collections', detail: 'Review paid bills by payment method', href: '/analytics', action: 'View report' }
  ].filter(Boolean);
  return (
    <section className="page-content">
      <header className="page-heading">
        <div><h1>Today at the club</h1><p>Money, bills, stock, and tasks that need attention.</p></div>
        <div className="header-actions"><button className="primary-button" onClick={() => navigate('/billing')}><Plus size={16} /> New guest bill</button></div>
      </header>
      <div className="metric-grid">
        <Metric icon={Wallet} color="green" label="Collected today" unit="KSh" value={amount.format(Number(summary?.revenue || 0))} detail="Paid bills only" onClick={() => navigate('/analytics')} />
        <Metric icon={ReceiptText} color="amber" label="Pending bills" value={pendingBills.length} detail={`${currency.format(pendingAmount)} awaiting payment`} onClick={() => navigate('/bills?status=Pending')} />
        <Metric icon={ClipboardList} color="blue" label="Pending requisitions" value={summary?.inventory?.pending_requisitions ?? '—'} detail="Awaiting review" onClick={() => navigate('/inventory?view=requests')} />
        <Metric icon={Boxes} color="red" label="Low-stock items" value={summary?.inventory?.low_stock_count ?? '—'} detail="At or below reorder level" onClick={() => navigate('/inventory?view=reorder')} />
      </div>
      <section className="section-card action-centre" aria-labelledby="action-centre-title">
        <div className="section-title"><div><h2 id="action-centre-title">Needs attention</h2><p>Start with the oldest financial and operational follow-ups.</p></div></div>
        <div className="action-list">
          {tasks.map(({ icon: Icon, title, detail, href, action }) => <button key={title} type="button" className="action-row" onClick={() => navigate(href)}>
            <span className="action-row-icon"><Icon size={18} /></span>
            <span><strong>{title}</strong><small>{detail}</small></span>
            <span className="action-row-link">{action}</span>
          </button>)}
        </div>
      </section>
      <section className="section-card">
        <div className="section-title"><div><h2>Today’s bills</h2><p>Confirm pending payments or open an invoice.</p></div><div className="header-actions"><button className="secondary-button" onClick={() => window.print()}><Printer size={15} /> Print</button><button className="secondary-button" onClick={() => { window.location.href = '/export_csv'; }}><ArrowDownToLine size={15} /> Export</button><button className="primary-button" onClick={() => navigate('/billing')}><Plus size={15} /> New bill</button></div></div>
        <div className="table-wrap">
          <table className="overview-billing-table"><thead><tr><th>Bill</th><th>Guest</th><th>Service</th><th className="num">Amount</th><th>Status</th><th>Payment</th><th>Action</th></tr></thead>
            <tbody>{transactions.length ? transactions.map((transaction) => <tr key={transaction.id}><td className="mono" data-label="Bill"><a href={`/invoice/${transaction.id}`}>{transaction.id}</a></td><td data-label="Guest">{transaction.customer_name}</td><td data-label="Service">{transaction.service_summary || transaction.category}</td><td className="num" data-label="Amount">{currency.format(Number(transaction.amount))}</td><td data-label="Status"><Status value={transaction.status} /></td><td data-label="Payment">{transaction.status === 'Paid' ? <>{transaction.payment_method}<small>{transaction.reference}</small></> : 'Awaiting payment'}</td><td data-label="Action">{transaction.status === 'Pending' ? <GuestPaymentForm transactionId={transaction.id} onSubmit={onSubmit} /> : <a className="text-button success-text" href={`/invoice/${transaction.id}`}>View invoice</a>}</td></tr>) : <EmptyRow columns={7} text="No guest bills have been recorded today." action={<button type="button" className="text-button" onClick={() => navigate('/billing')}>Create the first bill</button>} />}</tbody>
          </table>
        </div>
      </section>
    </section>
  );
}

function GuestPaymentForm({ transactionId, onSubmit }) {
  const [method, setMethod] = useState('M-Pesa');
  return <form action={`/confirm_payment/${transactionId}`} method="post" onSubmit={onSubmit} className="inline-form">
    <select name="payment_method" aria-label="Payment method" value={method} onChange={(event) => setMethod(event.target.value)}>
      <option value="M-Pesa">M-Pesa</option>
      <option value="Cash">Cash</option>
    </select>
    {method === 'M-Pesa' && <input name="reference" placeholder="10-character M-Pesa ref" maxLength="10" aria-label="M-Pesa transaction reference" required />}
    <button className="text-button success-text">Confirm payment</button>
  </form>;
}

function Metric({ icon: Icon, color, label, value, detail, unit, onClick }) {
  return (
    <button type="button" className={`metric-card${onClick ? ' metric-card-clickable' : ''}`} onClick={onClick} aria-label={onClick ? label : undefined}>
      <div className={`metric-icon ${color}`}><Icon size={19} /></div>
      <div className="metric-copy"><span>{label}</span><strong>{unit && <span className="metric-unit">{unit}</span>}{value}</strong><small>{detail}</small></div>
    </button>
  );
}

function AuditLogPage({ data, navigate }) {
  const payload = data || {};
  const filters = payload.filters || {};
  const total = payload.total || 0;
  const page = payload.page || 1;
  const pages = payload.pages || 1;
  const queryFor = (nextPage) => {
    const params = new URLSearchParams();
    if (filters.q) params.set('q', filters.q);
    if (filters.action) params.set('action', filters.action);
    if (filters.entity_type) params.set('entity_type', filters.entity_type);
    if (nextPage && nextPage > 1) params.set('page', String(nextPage));
    const query = params.toString();
    return query ? `/audit-log?${query}` : '/audit-log';
  };
  const exportQuery = queryFor(1).split('?')[1] || '';
  return <section className="page-content">
    <PortalHeader
      title="Financial and stock audit trail"
      description="Immutable record of bills, payments, stock movements, approvals, asset changes, and recoveries"
      actions={<a className="secondary-button" href={`/export_audit_log_csv${exportQuery ? `?${exportQuery}` : ''}`}><ArrowDownToLine size={16} /> Export CSV</a>}
    />
    <section className="section-card">
      <form method="get" action="/audit-log" className="audit-filter-bar">
        <label>Search<input name="q" defaultValue={filters.q || ''} placeholder="Actor, action, entity, ID, or summary" /></label>
        <label>Action<select name="action" defaultValue={filters.action || ''}><option value="">All actions</option>{(payload.actions || []).map((action) => <option key={action} value={action}>{action.replaceAll('_', ' ')}</option>)}</select></label>
        <label>Entity<select name="entity_type" defaultValue={filters.entity_type || ''}><option value="">All entity types</option>{(payload.entity_types || []).map((entity) => <option key={entity} value={entity}>{entity.replaceAll('_', ' ')}</option>)}</select></label>
        <div className="audit-filter-actions"><button className="secondary-button" type="submit"><Search size={15} /> Filter</button><a className="text-button" href="/audit-log">Clear</a></div>
      </form>
    </section>
    <section className="section-card">
      <div className="section-title"><div><span className="section-index">01</span><div><h2>Control events</h2><p>{total ? `${total} matching event${total === 1 ? '' : 's'} · page ${page} of ${pages}` : 'No control events match this filter'}</p></div></div></div>
      <div className="table-wrap"><table><thead><tr><th>When</th><th>Actor</th><th>Action</th><th>Entity</th><th>Summary</th><th>Details</th></tr></thead><tbody>
        {(payload.entries || []).length ? payload.entries.map((entry) => <tr key={entry.id}>
          <td>{entry.created_at ? new Date(entry.created_at).toLocaleString('en-GB') : '—'}</td>
          <td>{entry.actor || 'system'}</td>
          <td><span className="type-pill">{entry.action.replaceAll('_', ' ')}</span></td>
          <td>{entry.entity_type ? entry.entity_type.replaceAll('_', ' ') : '—'}{entry.entity_id ? <small className="mono">{entry.entity_id}</small> : null}</td>
          <td>{entry.summary}</td>
          <td>{entry.details ? <details className="audit-detail"><summary>View</summary><pre>{typeof entry.details === 'string' ? entry.details : JSON.stringify(entry.details, null, 2)}</pre></details> : <span className="muted">—</span>}</td>
        </tr>) : <EmptyRow columns={6} text="No audit log entries match this filter." />}
      </tbody></table></div>
      {pages > 1 && <div className="audit-pagination"><button type="button" className="secondary-button" disabled={page <= 1} onClick={() => navigate(queryFor(page - 1))}>Previous</button><span className="muted">Page {page} of {pages}</span><button type="button" className="secondary-button" disabled={page >= pages} onClick={() => navigate(queryFor(page + 1))}>Next</button></div>}
    </section>
  </section>;
}

function MpesaReconciliationPage({ data, role, onSubmit, navigate }) {
  const payload = data || {};
  const summary = payload.summary || {};
  const lines = payload.lines || [];
  const unmatchedBills = payload.unmatched_bills || [];
  if (role !== 'admin') return <section className="page-content"><div className="section-card"><p>Administrator access is required for M-Pesa reconciliation.</p></div></section>;
  return <section className="page-content">
    <PortalHeader
      title="M-Pesa statement reconciliation"
      description={`Match paid M-Pesa guest bills against the club paybill ${payload.paybill || ''} statement`}
      actions={<>
        <a className="secondary-button" href="/mpesa-reconciliation/template"><ArrowDownToLine size={16} /> Statement template</a>
        <a className="secondary-button" href="/export_csv"><ArrowDownToLine size={16} /> Bills export</a>
      </>}
    />
    <div className="metric-grid">
      <Metric icon={CircleDollarSign} color="green" label="Statement lines" value={summary.statement_count ?? 0} detail={`Total ${currency.format(Number(summary.statement_total || 0))}`} onClick={() => navigate('/mpesa-reconciliation')} />
      <Metric icon={Check} color="blue" label="Matched" value={summary.matched_count ?? 0} detail={`${currency.format(Number(summary.matched_total || 0))} matched`} onClick={() => navigate('/mpesa-reconciliation')} />
      <Metric icon={Activity} color="amber" label="Unresolved statement lines" value={summary.unmatched_count ?? 0} detail={`${summary.mismatch_count ?? 0} amount mismatch · ${currency.format(Number(summary.unmatched_total || 0))}`} onClick={() => navigate('/mpesa-reconciliation')} />
      <Metric icon={CircleDollarSign} color="red" label="Paid bills not on statement" value={summary.missing_bill_count ?? 0} detail={`${currency.format(Number(summary.missing_bill_total || 0))} awaiting statement`} onClick={() => navigate('/mpesa-reconciliation')} />
    </div>
    <section className="section-card">
      <div className="section-title"><div><span className="section-index">01</span><div><h2>Import M-Pesa statement</h2><p>Upload the paybill CSV statement. Rows are matched automatically by receipt reference and exact amount; duplicates are skipped.</p></div></div></div>
      <form action="/mpesa-reconciliation/import" method="post" encType="multipart/form-data" onSubmit={onSubmit} className="reconciliation-upload">
        <label>Statement CSV file<input type="file" name="file" accept=".csv,text/csv" required /></label>
        <button className="primary-button" type="submit"><ArrowDownToLine size={16} /> Import statement</button>
      </form>
    </section>
    <section className="section-card">
      <div className="section-title"><div><span className="section-index">02</span><div><h2>Statement lines</h2><p>Unmatched lines can be matched manually to a paid M-Pesa bill with the same amount</p></div></div></div>
      <div className="table-wrap"><table><thead><tr><th>Receipt / reference</th><th>Payment date</th><th>Payer / account</th><th className="num">Amount</th><th>Status</th><th>Matched bill</th><th>Actions</th></tr></thead><tbody>
        {lines.length ? lines.map((line) => {
          const candidates = unmatchedBills.filter((bill) => Number(bill.amount) === Number(line.amount));
          return <tr key={line.id}>
            <td className="mono">{line.reference}<small>{line.imported_by ? `Imported by ${line.imported_by}` : ''}</small></td>
            <td>{line.paid_at || '—'}<small>{line.imported_at ? `Imported ${formatDate(line.imported_at)}` : ''}</small></td>
            <td>{line.payer_name || '—'}<small>{line.account_number || ''}</small></td>
            <td className="num">{currency.format(Number(line.amount))}</td>
            <td><Status value={line.status} /></td>
            <td>{line.matched_bill ? <><a href={`/invoice/${line.matched_bill.id}`} className="text-button">{line.matched_bill.id}</a><small>{line.matched_bill.customer_name} · {line.matched_bill.reference}</small>{line.matched_by && <small>Matched by {line.matched_by}</small>}</> : <span className="muted">Not matched</span>}</td>
            <td>{line.matched_bill ? <form action={`/mpesa-reconciliation/${line.id}/unmatch`} method="post" onSubmit={onSubmit}><button className="text-button danger-text">Unmatch</button></form> : <form action={`/mpesa-reconciliation/${line.id}/match`} method="post" onSubmit={onSubmit} className="reconciliation-match-form">{candidates.length ? <><select name="transaction_id" required defaultValue=""><option value="">Select paid bill</option>{candidates.map((bill) => <option key={bill.id} value={bill.id}>{bill.id} · {bill.customer_name} · {bill.reference}</option>)}</select><button className="text-button success-text">Match</button></> : <span className="muted">No paid bill with this amount</span>}</form>}</td>
          </tr>;
        }) : <EmptyRow columns={7} text="No statement lines imported yet." />}
      </tbody></table></div>
    </section>
    <section className="section-card">
      <div className="section-title"><div><span className="section-index">03</span><div><h2>Paid M-Pesa bills not yet on the statement</h2><p>Confirm these receipts appear in the M-Pesa statement and import the missing lines</p></div></div></div>
      <div className="table-wrap"><table><thead><tr><th>Bill</th><th>Date</th><th>Guest</th><th>Service</th><th className="num">Amount</th><th>Reference</th><th>Confirmed by</th></tr></thead><tbody>
        {unmatchedBills.length ? unmatchedBills.map((bill) => <tr key={bill.id}>
          <td className="mono"><a href={`/invoice/${bill.id}`}>{bill.id}</a></td>
          <td>{formatDate(bill.date)}</td>
          <td>{bill.customer_name}</td>
          <td>{bill.service_summary || bill.category}</td>
          <td className="num">{currency.format(Number(bill.amount))}</td>
          <td className="mono">{bill.reference || '—'}</td>
          <td>{bill.confirmed_by || '—'}</td>
        </tr>) : <EmptyRow columns={7} text="Every paid M-Pesa bill is matched to a statement line." />}
      </tbody></table></div>
    </section>
  </section>;
}

function PortalRouter({ path, portal, summary, role, user, navigate, onSubmit }) {
  if (path === '/') return <Overview summary={summary} navigate={navigate} onSubmit={onSubmit} />;
  if (path === '/expenses') return <ExpensesPage data={portal} role={role} user={user} navigate={navigate} onSubmit={onSubmit} />;
  if (path === '/transfers') return <TransfersPage data={portal} role={role} user={user} navigate={navigate} onSubmit={onSubmit} />;
  if (path === '/admin') return <AdminPage data={portal} user={user} onSubmit={onSubmit} />;
  if (path === '/billing') return <BillingPage data={portal} onSubmit={onSubmit} navigate={navigate} />;
  if (path === '/bills') return <BillSearchPage />;
  if (path === '/inventory/import') return <InventoryImportPage role={role} navigate={navigate} />;
  if (path === '/admin/legacy-bills') return <LegacyBillsPage role={role} />;
  if (path === '/manage_services') return <ServicesPage data={portal} onSubmit={onSubmit} />;
  if (path === '/procurement_analytics') return <ProcurementPage data={portal} navigate={navigate} />;
  if (path === '/fixed_assets') return <FixedAssetsPage data={portal} role={role} navigate={navigate} onSubmit={onSubmit} />;
  if (path === '/recovery_receivables') return <RecoveryReceivablesPage data={portal} role={role} navigate={navigate} onSubmit={onSubmit} />;
  if (path === '/hr/attendance') return <AttendancePage data={portal} navigate={navigate} onSubmit={onSubmit} />;
  if (path === '/hr/staff/add') return <AddStaffPage onSubmit={onSubmit} />;
  if (path === '/hr/report') return <HrReportPage data={portal} navigate={navigate} />;
  if (path === '/analytics') return <SalesAnalyticsPage data={portal} role={role} onSubmit={onSubmit} navigate={navigate} />;
  if (path === '/shift_report') return <ShiftReportPage data={portal} navigate={navigate} />;
  if (path === '/mpesa-reconciliation') return <MpesaReconciliationPage data={portal} role={role} onSubmit={onSubmit} navigate={navigate} />;
  if (path === '/audit-log') return <AuditLogPage data={portal} navigate={navigate} />;
  if (path.startsWith('/hr/staff/')) return <StaffLedgerPage data={portal} navigate={navigate} />;
  return <section className="page-content"><div className="section-card"><p>This screen is not available.</p></div></section>;
}

function PortalHeader({ title, description, actions }) {
  return <header className="page-heading"><div className="club-heading"><div className="club-emblem">TGC</div><div><h1>{title}</h1><p>{description}</p></div></div>{actions && <div className="header-actions">{actions}</div>}</header>;
}

function ActionMenu({ label = 'More actions', children }) {
  const close = (event) => {
    const details = event.currentTarget.closest('details');
    if (details) details.open = false;
  };
  return <details className="action-menu"><summary className="secondary-button">{label}<ChevronDown size={15} /></summary><div className="action-menu-panel" onClick={close}>{children}</div></details>;
}

function RowActionMenu({ label = 'Actions', children, title = 'Actions' }) {
  const [open, setOpen] = useState(false);
  return <><button type="button" className="text-button row-action-trigger" onClick={(event) => { event.preventDefault(); setOpen(true); }}>{label}<ChevronDown size={13} /></button>{open && <Modal title={title} description="Select an action." onClose={() => setOpen(false)}><div className="row-action-sheet" onClick={(event) => { if (!event.target.closest('form')) setOpen(false); }}>{children}</div></Modal>}</>;
}

function DataTable({ headers, children, empty = 'No records found.' }) {
  const rows = React.Children.toArray(children).filter(Boolean);
  return <div className="table-wrap"><table><thead><tr>{headers.map((header) => {
    const cell = typeof header === 'string' ? { label: header } : header;
    return <th key={cell.label} className={cell.num ? 'num' : undefined}>{cell.label}</th>;
  })}</tr></thead><tbody>{rows.length ? rows : <EmptyRow columns={headers.length} text={empty} />}</tbody></table></div>;
}

function FormField({ label, name, type = 'text', required = false, ...props }) {
  return <label>{label}<input name={name} type={type} required={required} {...props} /></label>;
}

function FormSection({ title, description, children }) {
  return <fieldset className="form-section"><legend><strong>{title}</strong>{description && <small>{description}</small>}</legend><div className="form-section-grid">{children}</div></fieldset>;
}

function ExpensesPage({ data, role, user, navigate, onSubmit }) {
  const pageParams = new URLSearchParams(window.location.search);
  const [filter, setFilter] = useState(pageParams.get('type') || 'ALL');
  const [view, setView] = useState(pageParams.get('view') || 'documents');
  const [workflowFilter, setWorkflowFilter] = useState('ALL');
  const requestedView = pageParams.get('view');
  useEffect(() => {
    if (requestedView) setView(requestedView);
  }, [requestedView]);
  const [lineRows, setLineRows] = useState([{ id: 0 }]);
  const [receiptExpenseId, setReceiptExpenseId] = useState('');
  const [payExpenseId, setPayExpenseId] = useState('');
  if (!data) return <div className="loading">Loading procurement register…</div>;

  const now = new Date();
  const todayIso = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-${String(now.getDate()).padStart(2, '0')}`;
  const activeSuppliers = (data.suppliers || []).filter((supplier) => supplier.is_active);
  const workflowFilters = [
    ['ALL', 'All statuses'],
    ['Pending Approval', 'Needs approval'],
    ['Pending Purchase', 'Ready for payment'],
    ['Partially Paid', 'Partially paid'],
    ['AWAITING_RECEIPT', 'Awaiting receipt']
  ];
  const matchesWorkflow = (expense) => {
    if (workflowFilter === 'ALL') return true;
    if (workflowFilter === 'AWAITING_RECEIPT') {
      return ['PENDING', 'PARTIALLY_RECEIVED'].includes(expense.receipt_status);
    }
    return expense.status === workflowFilter;
  };
  const workflowCounts = Object.fromEntries(workflowFilters.map(([status]) => [
    status,
    data.expenses.filter((expense) => status === 'ALL' || (status === 'AWAITING_RECEIPT'
      ? ['PENDING', 'PARTIALLY_RECEIVED'].includes(expense.receipt_status)
      : expense.status === status)).length
  ]));
  const visibleExpenses = data.expenses.filter((expense) =>
    (filter === 'ALL' || expense.doc_type.toUpperCase() === filter) && matchesWorkflow(expense)
  );
  const estimatedPending = data.expenses
    .filter((expense) => ['Pending Approval', 'Pending Purchase', 'Partially Paid'].includes(expense.status))
    .reduce((sum, expense) => sum + Math.max(0, Number(expense.estimated_amount) - Number(expense.actual_amount)), 0);
  const awaitingReceipt = data.expenses.filter((expense) =>
    ['PENDING', 'PARTIALLY_RECEIVED'].includes(expense.receipt_status)
  );
  const outstandingReceiptValue = awaitingReceipt.reduce(
    (sum, expense) => sum + Number(expense.outstanding_value || 0), 0
  );
  const receiptExpense = data.expenses.find((expense) => expense.id === receiptExpenseId);
  const payExpense = data.expenses.find((expense) => expense.id === payExpenseId);
  const outstandingReceiptLines = receiptExpense
    ? receiptExpense.lines.filter((line) => line.outstanding > 0)
    : [];

  const fillLine = (event) => {
    const itemId = event.currentTarget.value;
    const row = event.currentTarget.closest('.purchase-line');
    const item = (data.inventory_items || []).find((entry) => String(entry.id) === itemId);
    if (!item || !row) return;
    const description = row.querySelector('input[name="line_description[]"]');
    const category = row.querySelector('select[name="line_category[]"]');
    const unitCost = row.querySelector('input[name="line_unit_cost[]"]');
    if (description) description.value = item.name;
    if (category) category.value = item.category;
    if (unitCost && !unitCost.value && item.unit_cost) unitCost.value = item.unit_cost;
  };

  return <section className="page-content">
    <PortalHeader title="Procurement" description="Purchase documents, receipts, approvals, and supplier payments" actions={<><button className="secondary-button" onClick={() => navigate('/procurement_analytics')}><ChartColumn size={15} /> Analytics</button><button className="primary-button" onClick={() => setView('new')}><Plus size={15} /> New document</button></>} />
    <div className="page-tabs" role="tablist" aria-label="Procurement views">
      {[['documents', 'Documents'], ['new', 'New document'], ['suppliers', 'Suppliers']].map(([id, label]) => <button key={id} type="button" role="tab" aria-selected={view === id} className={view === id ? 'page-tab-current' : ''} onClick={() => setView(id)}>{label}</button>)}
    </div>
    <div className="metric-grid">
      <Metric icon={ClipboardList} color="amber" label="Open documents" value={data.expenses.filter((expense) => ['Pending Approval', 'Pending Purchase', 'Partially Paid'].includes(expense.status)).length} detail={`Balance ${currency.format(estimatedPending)}`} onClick={() => navigate('/expenses')} />
      <Metric icon={CircleDollarSign} color="green" label="Spend this month" unit="KSh" value={amount.format(Number(data.spend_month))} detail="Recorded payment history" onClick={() => navigate('/expenses')} />
      <Metric icon={CircleDollarSign} color="blue" label="Spend this year" unit="KSh" value={amount.format(Number(data.spend_year))} detail="Recorded payment history" onClick={() => navigate('/expenses')} />
      <Metric icon={PackageCheck} color="violet" label="Awaiting receipt" value={awaitingReceipt.length} detail={`${currency.format(outstandingReceiptValue)} outstanding`} onClick={() => navigate('/expenses?type=ALL')} />
    </div>

    {view === 'new' && <section className="section-card">
      <div className="section-title"><div><h2>Create a purchase document</h2><p>Approval and goods receipt remain separate controls.</p></div></div>
      <form action="/create_expense_order" method="post" onSubmit={onSubmit} className="purchase-form">
        <FormSection title="Document details" description="Who is buying, from which supplier, and for which department">
          <label>Document type<select name="doc_type"><option value="LPO">Local purchase order</option><option value="Bill">Bill requisition</option></select></label>
          <label>Supplier<select name="supplier_id" required={activeSuppliers.length > 0}><option value="">Unassigned supplier</option>{activeSuppliers.map((supplier) => <option key={supplier.id} value={supplier.id}>{supplier.name}</option>)}</select></label>
          <label>Department or cost centre<select name="department_id"><option value="">Unassigned department</option>{(data.departments || []).map((department) => <option key={department.id} value={department.id}>{department.name}</option>)}</select></label>
          <FormField label="Assigned buyer or caretaker" name="caretaker_name" maxLength="100" required />
        </FormSection>
        <div className="form-section">
          <div className="form-section-head"><strong>Purchase lines</strong><small>Add one line per item or service.</small></div>
          <div className="purchase-lines">
            {lineRows.map((row, index) => <div className="purchase-line" key={row.id}>
              <div className="purchase-line-head"><strong>Line {index + 1}</strong>{lineRows.length > 1 && <button type="button" className="text-button danger-text" onClick={() => setLineRows(lineRows.filter((entry) => entry.id !== row.id))}>Remove line</button>}</div>
              <div className="purchase-line-fields">
                <label className="full">Inventory item (optional)<select name="line_item_id[]" defaultValue="" onChange={fillLine}><option value="">Non-stock or service</option>{(data.inventory_items || []).filter((item) => item.is_active).map((item) => <option key={item.id} value={item.id}>{item.name} · {item.category}</option>)}</select></label>
                <label className="full">Description<input name="line_description[]" maxLength="500" required placeholder={`Line ${index + 1} description`} /></label>
                <label>Category<select name="line_category[]" defaultValue="Services & Other">{(data.categories || []).map((category) => <option key={category}>{category}</option>)}</select></label>
                <label>Quantity<input name="line_quantity[]" type="number" min="0.001" step="0.001" defaultValue="1" required /></label>
                <label>Unit cost (KSh)<input name="line_unit_cost[]" type="number" min="0.01" step="0.01" required /></label>
              </div>
            </div>)}
          </div>
          <div className="purchase-actions">
            <button type="button" className="secondary-button" onClick={() => setLineRows([...lineRows, { id: Date.now() }])}><Plus size={15} /> Add line</button>
            <button className="primary-button" type="submit">Submit for approval <Plus size={15} /></button>
          </div>
        </div>
      </form>
    </section>}

    {view === 'suppliers' && <section className="section-card">
      <div className="section-title"><div><h2>Suppliers</h2><p>Contacts and payment terms used across procurement.</p></div></div>
      {role === 'admin' && <form action="/suppliers/add" method="post" onSubmit={onSubmit} className="portal-form">
        <FormSection title="Supplier details" description="Who you buy from and who to contact">
          <FormField label="Supplier name" name="name" maxLength="120" required />
          <FormField label="Contact person" name="contact_person" maxLength="120" />
          <FormField label="Phone" name="phone" maxLength="40" />
        </FormSection>
        <FormSection title="Contact and terms" description="How to reach the supplier and when payment is due">
          <FormField label="Email" name="email" maxLength="120" />
          <FormField label="Payment terms (days)" name="payment_terms_days" type="number" min="0" max="365" defaultValue="30" required />
          <FormField label="Address" name="address" maxLength="255" />
        </FormSection>
        <div className="form-section-actions"><button className="primary-button" type="submit">Add supplier <Plus size={15} /></button></div>
      </form>}
      <DataTable headers={['Supplier', 'Contact', 'Phone / email', 'Terms', 'Status', 'Actions']}>
        {(data.suppliers || []).length ? data.suppliers.map((supplier) => <tr key={supplier.id}>
          <td><strong>{supplier.name}</strong><small>#{supplier.id}</small></td>
          <td>{supplier.contact_person || '—'}<small>{supplier.address || '—'}</small></td>
          <td>{supplier.phone || '—'}<small>{supplier.email || '—'}</small></td>
          <td>{plural(supplier.payment_terms_days ?? 30, 'day')}</td>
          <td><Status value={supplier.is_active ? 'ACTIVE' : 'INACTIVE'} /></td>
          <td>{role === 'admin' ? <form action={`/suppliers/${supplier.id}/toggle`} method="post" onSubmit={onSubmit}><button className="text-button">{supplier.is_active ? 'Deactivate' : 'Activate'}</button></form> : <span className="muted">—</span>}</td>
        </tr>) : <EmptyRow columns={6} text="No suppliers recorded yet." />}
      </DataTable>
    </section>}

    {view === 'documents' && <section className="section-card" id="purchase-documents">
      <div className="section-title"><div><h2>Purchase documents</h2><p>{plural(visibleExpenses.length, 'document')} shown</p></div></div>
      <div className="tabs portal-tabs" aria-label="Filter documents by status">{workflowFilters.map(([status, label]) => <button key={status} type="button" className={workflowFilter === status ? 'tab-current' : ''} aria-pressed={workflowFilter === status} onClick={() => setWorkflowFilter(status)}>{label} <span>{workflowCounts[status]}</span></button>)}</div>
      <div className="tabs portal-tabs">{[['ALL', 'All'], ['LPO', 'LPOs'], ['BILL', 'Bills']].map(([value, label]) => <button key={value} className={filter === value ? 'tab-current' : ''} onClick={() => { setFilter(value); setWorkflowFilter('ALL'); navigate(value === 'ALL' ? '/expenses' : `/expenses?type=${value}`); }}>{label} <span>{data.counts[value.toLowerCase()] ?? data.counts.all}</span></button>)}</div>
      <div className="purchase-doc-list">
        {visibleExpenses.length ? visibleExpenses.map((expense) => {
          const receiptRequired = expense.receipt_status !== 'NOT_REQUIRED';
          const balance = Number(expense.ordered_value || 0) - Number(expense.actual_amount || 0);
          return <article className="doc-sheet" key={expense.id}>
            <header className="doc-sheet-head">
              <div className="doc-heading">
                <span className="doc-type">{expense.doc_type === 'Bill' ? 'Bill requisition' : expense.doc_type === 'LPO' ? 'Local purchase order' : expense.doc_type}</span>
                <div className="doc-title-row"><strong>{expense.id}</strong><span>{expense.date_created}</span></div>
              </div>
              <div className="doc-head-right">
                <div className="doc-head-statuses"><Status value={expense.status} /><Status value={expense.receipt_status} /><Status value={expense.match_status} /></div>
                <RowActionMenu label="Print" title="Print document"><a className="menu-item" href={`/lpo/${expense.id}`} target="_blank" rel="noreferrer">A4 document</a><a className="menu-item" href={`/lpo_thermal/${expense.id}`} target="_blank" rel="noreferrer">Thermal slip</a></RowActionMenu>
              </div>
            </header>
            <div className="doc-sheet-grid">
              <div className="doc-sheet-main">
                <section className="doc-party">
                  <span className="doc-label">Supplier</span>
                  <strong>{expense.supplier || 'Unassigned supplier'}</strong>
                  <span>{expense.department || 'Unassigned department'} · Buyer / caretaker: {expense.caretaker_name}</span>
                </section>
                <section className="doc-lines">
                  <span className="doc-label">Line items</span>
                  {expense.lines?.length > 0 ? <table className="doc-items-table"><thead><tr><th>Description</th><th>Qty</th><th>Unit cost</th><th>Total</th></tr></thead><tbody>{expense.lines.map((line) => <tr key={line.line_no}><td><strong>{line.description}</strong>{line.item && <small>{line.item}</small>}</td><td>{line.quantity_ordered}</td><td>{currency.format(Number(line.unit_cost))}</td><td>{currency.format(Number(line.line_total))}</td></tr>)}</tbody></table> : <p>{expense.item_description}</p>}
                  {expense.rejection_reason && <p className="rejection-note">{expense.rejection_reason}</p>}
                </section>
              </div>
              <aside className="doc-summary">
                <span className="doc-label">Summary</span>
                <div className="doc-summary-row"><span>Ordered</span><strong>{currency.format(Number(expense.ordered_value || 0))}</strong></div>
                {receiptRequired && <div className="doc-summary-row"><span>Received</span><strong>{currency.format(Number(expense.received_value || 0))}</strong></div>}
                <div className="doc-summary-row"><span>Paid</span><strong>{currency.format(Number(expense.actual_amount))}</strong></div>
                <div className="doc-summary-row doc-summary-balance"><span>Balance due</span><strong>{currency.format(balance > 0 ? balance : 0)}</strong></div>
                {receiptRequired && Number(expense.outstanding_value || 0) > 0 && <p className="doc-summary-note">Outstanding receipt: {currency.format(Number(expense.outstanding_value))}</p>}
                {Number(expense.price_variance || 0) !== 0 && <p className="doc-summary-note rejection-note">Price variance: {currency.format(Number(expense.price_variance))}</p>}
              </aside>
            </div>
            <footer className="doc-sheet-footer">
              <div className="doc-audit">
                <span>Prepared by <strong>{expense.logged_by || '—'}</strong></span>
                <span>Approved by <strong>{expense.approved_by || 'Pending'}</strong></span>
                {expense.receipts?.length > 0 && <span>GRNs <strong>{expense.receipts.map((receipt) => receipt.id).join(', ')}</strong></span>}
                {expense.payments?.length > 0 && <div className="doc-payment-history"><span className="doc-label">Payments</span>{expense.payments.map((payment) => <p key={payment.id}>{payment.date} · {currency.format(Number(payment.amount))} · {payment.paid_by || 'Unknown'}{payment.invoice_ref && ` · ${payment.invoice_ref}`}{payment.receipt_file && <> · <a href={`/expense_payment_receipt/${payment.id}`} target="_blank" rel="noreferrer">Proof</a></>}</p>)}</div>}
              </div>
              <div className="doc-actions">
                {expense.status === 'Pending Approval' && role === 'admin' && expense.logged_by !== user && <>
                  <form action={`/approve_expense/${expense.id}`} method="post" onSubmit={onSubmit}><button className="secondary-button success-text">Approve {expense.doc_type}</button></form>
                  <form action={`/reject_expense/${expense.id}`} method="post" onSubmit={onSubmit} className="doc-reject-form"><input name="reason" placeholder="Rejection reason" maxLength="500" required /><button className="text-button danger-text">Reject</button></form>
                </>}
                {expense.status === 'Pending Approval' && role === 'admin' && expense.logged_by === user && <span className="muted">You prepared this document. Another administrator must approve it.</span>}
                {expense.can_receive && role === 'admin' && <button type="button" className="secondary-button" onClick={() => setReceiptExpenseId(expense.id)}>Receive goods</button>}
                {['Pending Purchase', 'Partially Paid'].includes(expense.status) && role === 'admin' && expense.logged_by !== user && expense.can_pay && <button type="button" className="primary-button" onClick={() => setPayExpenseId(expense.id)}>Record payment</button>}
                {['Pending Purchase', 'Partially Paid'].includes(expense.status) && role === 'admin' && expense.logged_by !== user && !expense.can_pay && <span className="muted">Receive goods before recording payment.</span>}
                {['Pending Purchase', 'Partially Paid'].includes(expense.status) && role === 'admin' && expense.logged_by === user && <span className="muted">You prepared this document. Another administrator must record payment.</span>}
                {['Pending Approval', 'Pending Purchase', 'Partially Paid'].includes(expense.status) && role !== 'admin' && <span className="muted">Administrator access is required to approve, receive, or record payments.</span>}
              </div>
            </footer>
          </article>;
        }) : <div className="empty-row">No purchase or recovery documents match this filter.</div>}
      </div>
    </section>}

    {receiptExpense && <Modal title={`Receive goods for ${receiptExpense.id}`} onClose={() => setReceiptExpenseId('')}>
      <form action={`/receive_goods/${receiptExpense.id}`} method="post" onSubmit={(event) => { onSubmit(event).then((saved) => { if (saved) setReceiptExpenseId(''); }); }} className="form-grid">
        <FormSection title="Receipt details" description="Delivery note, date, and inspection notes">
          <FormField label="Delivery note or GRN reference" name="delivery_note_ref" maxLength="100" required />
          <FormField label="Received date" name="received_date" type="date" defaultValue={todayIso} required />
          <label className="full">Receipt notes<input name="notes" maxLength="2000" placeholder="Optional delivery or inspection notes" /></label>
        </FormSection>
        <div className="form-section">
          <div className="form-section-head"><strong>Items received</strong><small>Enter accepted, rejected, and unit cost for each line.</small></div>
          <div className="receipt-lines">
            {outstandingReceiptLines.map((line) => <div className="receipt-line" key={line.id}>
              <strong>{line.description}</strong>
              <small>Ordered {line.quantity_ordered} · Received {line.quantity_received} · Rejected {line.quantity_rejected} · Outstanding {line.outstanding}</small>
              <input type="hidden" name="line_id[]" value={line.id} />
              <label>Accepted quantity<input name="quantity_received[]" type="number" min="0" step="0.001" max={line.outstanding} defaultValue={line.outstanding} required /></label>
              <label>Rejected quantity<input name="quantity_rejected[]" type="number" min="0" step="0.001" max={line.outstanding} defaultValue="0" required /></label>
              <label>Quantity entered in<select name="quantity_uom[]" defaultValue="base"><option value="base">{line.unit_of_measure || 'Base unit'}</option>{line.purchase_unit && line.purchase_unit !== line.unit_of_measure && <option value="purchase">{line.purchase_unit} (×{line.units_per_purchase_unit})</option>}</select></label>
              <label>Unit cost (KSh per base unit)<input name="unit_cost[]" type="number" min="0.01" step="0.01" defaultValue={line.unit_cost} required /></label>
              <label>Price variance reason<input name="variance_reason[]" maxLength="500" placeholder="Required if unit cost differs" /></label>
            </div>)}
          </div>
        </div>
        <ModalActions onCancel={() => setReceiptExpenseId('')} submitLabel="Save receipt" />
      </form>
    </Modal>}

    {payExpense && <Modal title={`Record payment for ${payExpense.id}`} onClose={() => setPayExpenseId('')}>
      <form action={`/fulfill_expense/${payExpense.id}`} method="post" encType="multipart/form-data" onSubmit={(event) => { onSubmit(event).then((saved) => { if (saved) setPayExpenseId(''); }); }} className="form-grid">
        <FormSection title="Payment" description="Amount paid, invoice reference, and supporting evidence">
          <FormField label="Payment amount (KSh)" name="actual_amount" type="number" min="0.01" step="0.01" defaultValue={(Number(payExpense.estimated_amount) - Number(payExpense.actual_amount)).toFixed(2)} required />
          <FormField label="Invoice or payment reference" name="invoice_ref" maxLength="50" />
          <label className="full">Receipt file<input name="receipt_file" type="file" accept=".pdf,.jpg,.jpeg,.png" /></label>
          <label className="full">Receipt or service note<input name="service_ref_note" maxLength="500" placeholder="Optional note if there is no invoice reference" /></label>
          <label className="full">Variance reason<input name="variance_reason" maxLength="500" placeholder="Required when the payment differs from the ordered value" /></label>
        </FormSection>
        <ModalActions onCancel={() => setPayExpenseId('')} submitLabel="Record payment" />
      </form>
    </Modal>}
  </section>;
}


function LegacyBillsPage({ role }) {
  const [query, setQuery] = useState('');
  const [bills, setBills] = useState([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [file, setFile] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [result, setResult] = useState(null);

  const loadBills = async (search) => {
    setLoading(true);
    try {
      const response = await fetch(`/api/portal/legacy-bills?q=${encodeURIComponent(search)}`, { credentials: 'same-origin' });
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.error || 'Unable to load legacy bills.');
      setBills(payload.bills || []);
      setTotal(payload.total || 0);
      setError('');
    } catch (loadError) {
      setError(loadError.message);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (role !== 'admin') return undefined;
    const timer = window.setTimeout(() => loadBills(query), 250);
    return () => window.clearTimeout(timer);
  }, [query, role]);

  if (role !== 'admin') {
    return <section className="page-content"><PortalHeader title="Legacy bills" description="Administrator access is required." actions={<a className="secondary-button" href="/admin">Back to administration</a>} /><section className="section-card"><p className="muted" style={{ padding: 18 }}>Only administrators can import and search legacy bills.</p></section></section>;
  }

  const upload = async (event) => {
    event.preventDefault();
    if (!file) {
      setError('Choose an Excel file first.');
      return;
    }
    setBusy(true);
    setError('');
    setResult(null);
    const body = new FormData();
    body.append('file', file);
    try {
      const response = await fetch('/admin/legacy-bills/import', { method: 'POST', body, credentials: 'same-origin' });
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.error || 'Unable to import the file.');
      setResult(payload);
      setFile(null);
      await loadBills(query);
    } catch (loadError) {
      setError(loadError.message);
    } finally {
      setBusy(false);
    }
  };

  return <section className="page-content legacy-bills-page">
    <PortalHeader title="Legacy bills" description="Import paid historical bills and search the register by bill ID, guest, service, reference, or date." actions={<a className="secondary-button" href="/admin">Back to administration</a>} />
    <section className="section-card">
      <div className="section-title"><div><span className="section-index">01</span><div><h2>Bulk import paid bills</h2><p>Download the template, fill it in, and upload. Every row is marked Paid and gets a system bill ID.</p></div></div><a className="primary-button" href="/admin/legacy-bills/template"><ArrowDownToLine size={16}/> Download Excel template</a></div>
      <div className="import-notes"><p>Required fields: Customer Name, Historical Date, Service / Category, and Amount.</p><p>Payment method defaults to Cash, reference defaults to LEGACY, and pax defaults to 1. Imported bills are marked as legacy so they stay separate from new billing.</p></div>
      <form onSubmit={upload} className="import-upload">
        <label>Excel file<input type="file" accept=".xlsx" onChange={(event) => setFile(event.target.files?.[0] || null)} /></label>
        <button className="primary-button" type="submit" disabled={busy || !file}>{busy ? 'Importing…' : 'Import paid bills'}</button>
      </form>
      {error && <div className="alert alert-error import-alert" role="alert">{error}</div>}
      {result && <div className="legacy-import-result">
        <strong>{result.imported} bill{result.imported === 1 ? '' : 's'} imported</strong>
        {result.skipped > 0 && <span>{result.skipped} row{result.skipped === 1 ? '' : 's'} skipped</span>}
        {result.errors?.length > 0 && <div className="import-errors">{result.errors.map((item) => <p key={`${item.row}-${item.message}`}>Row {item.row}: {item.message}</p>)}</div>}
      </div>}
    </section>
    <section className="section-card">
      <div className="section-title"><div><span className="section-index">02</span><div><h2>Search legacy bills</h2><p>{loading ? 'Searching…' : `${total} matching bill${total === 1 ? '' : 's'}${total > 200 ? ' · showing the latest 200' : ''}`}</p></div></div><label className="table-search"><Search size={16}/><input value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Bill ID, guest, reference, or date" /></label></div>
      <DataTable headers={['Bill ID', 'Date', 'Guest', 'Service', 'Amount', 'Payment', 'Reference']} empty="No legacy bills found.">
        {bills.map((bill) => <tr key={bill.id}><td className="mono"><a className="text-button" href={`/invoice/${bill.id}`}>{bill.id}</a></td><td>{bill.date}<small>Legacy</small></td><td>{bill.customer_name}</td><td>{bill.category}</td><td>{currency.format(Number(bill.amount))}</td><td>{bill.payment_method}</td><td className="mono">{bill.reference}</td></tr>)}
      </DataTable>
    </section>
  </section>;
}

function AdminPage({ data, user, onSubmit }) {
  if (!data) return <div className="loading">Loading users…</div>;
  return <section className="page-content"><PortalHeader title="Administration" description="Manage staff access and club accounts" actions={<><a className="secondary-button" href="/admin/legacy-bills">Legacy bills</a><a className="secondary-button" href="/manage_services">Manage service pricing</a></>}/>
    <section className="section-card"><div className="section-title"><div><span className="section-index">01</span><div><h2>Create user account</h2><p>Administrators create accounts and reset passwords</p></div></div></div><form action="/admin/add_user" method="post" onSubmit={onSubmit} className="portal-form"><FormField label="Username" name="username" maxLength="64" required/><FormField label="Full name" name="name" maxLength="120" required/><FormField label="Password" name="password" type="password" required/><label>Role<select name="role"><option value="cashier">Cashier / Front Desk</option><option value="admin">Administrator</option></select></label><button className="primary-button">Create user <Plus size={15}/></button></form></section>
    <section className="section-card"><div className="section-title"><div><span className="section-index">02</span><div><h2>M-Pesa settings</h2><p>The Paybill number printed on guest bills and payment receipts</p></div></div></div><form action="/admin/mpesa" method="post" onSubmit={onSubmit} className="portal-form"><FormField label="M-Pesa Paybill number" name="mpesa_paybill" defaultValue={data.mpesa_paybill || ''} pattern="[0-9]{3,10}" inputMode="numeric" maxLength="10" required/><button className="primary-button">Save Paybill</button></form></section>
    <section className="section-card"><div className="section-title"><div><span className="section-index">03</span><div><h2>System users</h2><p>{plural(data.users.filter((account) => account.is_active !== false).length, 'active account')}</p></div></div></div><div className="user-grid">{data.users.map((account)=><article className="user-card" key={account.username}><header><div className="avatar">{account.name.slice(0,1).toUpperCase()}</div><div><strong>{account.name}</strong><small>{account.username} · {account.role} · {account.is_active === false ? 'Inactive' : 'Active'}</small></div></header><form action={`/admin/users/${encodeURIComponent(account.username)}/update`} method="post" onSubmit={onSubmit} className="stack-form"><input name="username" defaultValue={account.username} maxLength="64" required/><input name="name" defaultValue={account.name} maxLength="120" required/><select name="role" defaultValue={account.role}><option value="cashier">Cashier</option><option value="admin">Administrator</option></select><button className="secondary-button">Save details</button></form><form action={`/admin/users/${encodeURIComponent(account.username)}/password`} method="post" onSubmit={onSubmit} className="row-actions"><input name="password" type="password" minLength="8" placeholder="New password" required/><button className="text-button success-text">Change password</button></form>{account.is_active === false ? <form action={`/admin/users/${encodeURIComponent(account.username)}/reactivate`} method="post" onSubmit={onSubmit}><button className="text-button success-text">Reactivate user</button></form> : <form action={`/admin/users/${encodeURIComponent(account.username)}/deactivate`} method="post" onSubmit={(event)=>{if(account.username===user){event.preventDefault();return;} void confirmAndSubmit(event,onSubmit,{title:`Deactivate ${account.username}?`,message:'This blocks sign-in while preserving the account and its audit history.',confirmLabel:'Deactivate user',destructive:true});}}><button className="text-button danger-text" disabled={account.username===user}>{account.username===user?'Cannot deactivate current user':'Deactivate user'}</button></form>}<form action={`/admin/users/${encodeURIComponent(account.username)}/delete`} method="post" onSubmit={(event)=>{if(account.username===user){event.preventDefault();return;} void confirmAndSubmit(event,onSubmit,{title:`Delete ${account.username}?`,message:'This removes the user account. Existing records will retain the username.',confirmLabel:'Delete user',destructive:true});}}><button className="text-button danger-text" disabled={account.username===user}>Delete {account.username===user?'(current user)':'user'}</button></form></article>)}</div></section>
    <section className="section-card danger-card"><div className="section-title"><div><span className="section-index">!</span><div><h2>Clear operational data</h2><p>This permanently removes sales, procurement documents and receipts, inventory, fixed-asset records, recovery receivables, asset-transfer, attendance, and staff records.</p></div></div></div><div className="danger-content"><p><strong>Retained:</strong> administrator and other user accounts, service pricing, supplier master data, store locations, and department settings.</p><form action="/admin/clear-operational-data" method="post" onSubmit={(event)=>{void confirmAndSubmit(event,onSubmit,{title:'Clear operational data?',message:'This permanently removes operational records. User accounts, service pricing, suppliers, store locations, and departments will be retained. A database backup is created first.',confirmLabel:'Clear data',destructive:true});}} className="portal-form"><FormField label="Your current administrator password" name="current_password" type="password" autoComplete="current-password" required/><button className="danger-button" type="submit">Clear operational data</button></form></div></section>
  </section>;
}

function InventoryImportPage({ role, navigate }) {
  const [file, setFile] = useState(null);
  const [preview, setPreview] = useState(null);
  const [actions, setActions] = useState({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [result, setResult] = useState(null);

  if (role !== 'admin') {
    return <section className="page-content"><PortalHeader title="Import store items" description="Administrator access is required." actions={<a className="secondary-button" href="/inventory">Back to inventory</a>} /><section className="section-card"><p className="muted" style={{ padding: 18 }}>Only administrators can import store items.</p></section></section>;
  }

  const upload = async (event) => {
    event.preventDefault();
    if (!file) {
      setError('Choose an Excel file first.');
      return;
    }
    setBusy(true);
    setError('');
    setResult(null);
    const body = new FormData();
    body.append('file', file);
    try {
      const response = await fetch('/inventory/import/preview', { method: 'POST', body, credentials: 'same-origin' });
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.error || 'Unable to read the file.');
      setPreview(payload);
      setActions(Object.fromEntries(payload.rows.map((row) => [row.row, row.action])));
    } catch (loadError) {
      setError(loadError.message);
    } finally {
      setBusy(false);
    }
  };

  const apply = async () => {
    if (!preview) return;
    setBusy(true);
    setError('');
    try {
      const response = await fetch('/inventory/import/apply', {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ token: preview.token, actions })
      });
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.error || 'Unable to apply the import.');
      setResult(payload);
      setPreview(null);
      setFile(null);
    } catch (loadError) {
      setError(loadError.message);
    } finally {
      setBusy(false);
    }
  };

  return <section className="page-content import-page">
    <PortalHeader title="Import store items" description="Download the template, fill it in, preview differences, then apply only what you approve." actions={<a className="secondary-button" href="/inventory">Back to inventory</a>} />
    <section className="section-card">
      <div className="section-title"><div><span className="section-index">01</span><div><h2>Download the template</h2><p>Use the Items sheet. The Instructions and Example sheets are there to help.</p></div></div><a className="primary-button" href="/inventory/import/template"><ArrowDownToLine size={16} /> Download Excel template</a></div>
      <div className="import-notes"><p>Required fields: Item Name and Category. Unit, purchase unit, opening stock, reorder level, and item type use defaults when blank.</p><p>Existing item names are matched automatically. You can skip them or choose Update for each one.</p></div>
    </section>
    <section className="section-card">
      <div className="section-title"><div><span className="section-index">02</span><div><h2>Upload and preview</h2><p>Nothing is saved until you apply the reconciliation.</p></div></div></div>
      <form onSubmit={upload} className="import-upload">
        <label>Excel file<input type="file" accept=".xlsx" onChange={(event) => setFile(event.target.files?.[0] || null)} /></label>
        <button className="primary-button" type="submit" disabled={busy || !file}>{busy ? 'Reading file…' : 'Preview import'}</button>
      </form>
      {error && <div className="alert alert-error import-alert" role="alert">{error}</div>}
    </section>
    {preview && <section className="section-card">
      <div className="section-title"><div><span className="section-index">03</span><div><h2>Reconcile</h2><p>Review new items, existing items, differences, and errors before applying.</p></div></div></div>
      <div className="import-summary-grid">
        <div><span>New items</span><strong>{preview.summary.new}</strong></div>
        <div><span>Existing items</span><strong>{preview.summary.existing}</strong></div>
        <div><span>Errors</span><strong>{preview.summary.errors}</strong></div>
      </div>
      <div className="table-wrap"><table><thead><tr><th>Row</th><th>Item</th><th>Type / stock</th><th>Reconciliation</th><th>Action</th></tr></thead><tbody>
        {preview.rows.map((row) => <tr key={row.row}>
          <td>{row.row}</td>
          <td><strong>{row.name}</strong><small>{row.category}</small></td>
          <td>{row.type}<small>{row.stock} opening</small></td>
          <td>
            {row.status === 'error' ? <span className="import-status import-error">Needs attention</span> : row.status === 'existing' ? <span className="import-status import-existing">Existing item</span> : <span className="import-status import-new">New item</span>}
            {row.differences?.length > 0 && <div className="import-differences">{row.differences.map((difference) => <p key={difference.field}><strong>{difference.field}</strong>: current {difference.current}, incoming {difference.incoming}</p>)}</div>}
            {row.errors?.length > 0 && <div className="import-errors">{row.errors.map((message) => <p key={message}>{message}</p>)}</div>}
          </td>
          <td>{row.status === 'error' ? <span className="muted">Fix and re-upload</span> : <select value={actions[row.row] || row.action} onChange={(event) => setActions({ ...actions, [row.row]: event.target.value })}><option value="skip">Skip</option>{row.status === 'new' ? <option value="create">Create</option> : <option value="update">Update</option>}</select>}</td>
        </tr>)}
      </tbody></table></div>
      <div className="import-actions"><button className="primary-button" type="button" onClick={apply} disabled={busy}>{busy ? 'Applying…' : 'Apply selected rows'}</button><span className="muted">Existing items keep their current stock. Only new items use opening stock.</span></div>
    </section>}
    {result && <section className="section-card">
      <div className="section-title"><div><span className="section-index">04</span><div><h2>Import result</h2><p>Created {result.created}, updated {result.updated}, skipped {result.skipped}.</p></div></div><a className="secondary-button" href="/inventory">Return to inventory</a></div>
      {result.errors?.length > 0 && <div className="import-errors">{result.errors.map((item) => <p key={`${item.row}-${item.message}`}>Row {item.row} · {item.name}: {item.message}</p>)}</div>}
    </section>}
  </section>;
}

function BillSearchPage() {
  const initialParams = new URLSearchParams(window.location.search);
  const [query, setQuery] = useState(initialParams.get('q') || '');
  const [status, setStatus] = useState(initialParams.get('status') || '');
  const [date, setDate] = useState(initialParams.get('date') || '');
  const [bills, setBills] = useState([]);
  const [total, setTotal] = useState(0);
  const [pages, setPages] = useState(1);
  const [page, setPage] = useState(1);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [applied, setApplied] = useState({
    q: initialParams.get('q') || '',
    status: initialParams.get('status') || '',
    date: initialParams.get('date') || ''
  });

  const load = async ({ nextPage = 1, nextQuery = query, nextStatus = status, nextDate = date } = {}) => {
    setApplied({ q: nextQuery, status: nextStatus, date: nextDate });
    setLoading(true);
    setError('');
    try {
      const params = new URLSearchParams({ q: nextQuery, status: nextStatus, date: nextDate, page: String(nextPage) });
      const response = await fetch(`/api/portal/bills?${params}`, { credentials: 'same-origin' });
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.error || 'Unable to search bills.');
      setBills(payload.bills || []);
      setTotal(payload.total || 0);
      setPages(payload.pages || 1);
      setPage(payload.page || 1);
    } catch (loadError) {
      setError(loadError.message);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => { load(); }, []);

  const submit = (event) => {
    event.preventDefault();
    load({ nextPage: 1, nextQuery: query, nextStatus: status, nextDate: date });
  };

  const clear = () => {
    setQuery('');
    setStatus('');
    setDate('');
    load({ nextPage: 1, nextQuery: '', nextStatus: '', nextDate: '' });
  };

  return <section className="page-content bill-search-page">
    <PortalHeader title="Bill search" description="Search every bill by bill ID, guest, service, reference, date, status, or amount." actions={<><a className="secondary-button" href={`/bills/export/csv?${new URLSearchParams(applied)}`}>Export CSV</a><a className="secondary-button" href={`/bills/export/xlsx?${new URLSearchParams(applied)}`}>Export Excel</a><a className="secondary-button" href="/billing">New guest bill</a></>} />
    <section className="section-card">
      <form className="bill-search-bar" onSubmit={submit}>
        <label className="bill-search-query"><Search size={17}/><input value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Bill ID, guest, service, reference, or amount" /></label>
        <label>Status<select value={status} onChange={(event) => setStatus(event.target.value)}><option value="">All statuses</option><option value="Paid">Paid</option><option value="Pending">Pending</option><option value="Void">Void</option></select></label>
        <label>Bill date<input type="date" value={date} onChange={(event) => setDate(event.target.value)} /></label>
        <button className="primary-button" type="submit" disabled={loading}>{loading ? 'Searching…' : 'Search'}</button>
        <button className="secondary-button" type="button" onClick={clear}>Clear</button>
      </form>
      {error && <div className="alert alert-error" role="alert">{error}</div>}
      <div className="bill-search-summary"><strong>{loading ? 'Searching…' : `${total} bill${total === 1 ? '' : 's'} found`}</strong><span className="muted">Page {page} of {pages}</span></div>
      <DataTable headers={['Bill', 'Date', 'Guest', 'Pax', 'Service', 'Amount', 'Status', 'Payment', 'Action']} empty="No bills match this search.">
        {bills.map((bill) => <tr key={bill.id}><td className="mono"><a className="text-button" href={`/invoice/${bill.id}`}>{bill.id}</a></td><td>{bill.date}</td><td>{bill.customer_name}</td><td className="num">{bill.guest_pax || 1}</td><td>{bill.service_summary}</td><td className="num">{currency.format(Number(bill.amount))}</td><td><Status value={bill.status}/></td><td>{bill.payment_method}<small>{bill.reference}</small></td><td><a className="text-button success-text" href={`/invoice/${bill.id}`}>Open invoice</a></td></tr>)}
      </DataTable>
      <div className="bill-search-pagination"><button type="button" className="secondary-button" disabled={loading || page <= 1} onClick={() => load({ nextPage: page - 1, nextQuery: query, nextStatus: status, nextDate: date })}>Previous</button><span className="muted">Page {page} of {pages}</span><button type="button" className="secondary-button" disabled={loading || page >= pages} onClick={() => load({ nextPage: page + 1, nextQuery: query, nextStatus: status, nextDate: date })}>Next</button></div>
    </section>
  </section>;
}

const BILLING_DRAFT_KEY = 'tgc_billing_draft';

function readBillingDraft() {
  try {
    const raw = window.sessionStorage.getItem(BILLING_DRAFT_KEY);
    return raw ? JSON.parse(raw) : {};
  } catch (error) {
    return {};
  }
}

function BillingPage({ data, onSubmit, navigate }) {
  const [savedDraft] = useState(() => readBillingDraft());
  const [lines, setLines] = useState(savedDraft.lines || []);
  const [query, setQuery] = useState(savedDraft.query || '');
  const [category, setCategory] = useState(savedDraft.category || 'ALL');
  const [guestName, setGuestName] = useState(savedDraft.guestName || '');
  const [guestPax, setGuestPax] = useState(savedDraft.guestPax || '1');
  const [customAccount, setCustomAccount] = useState(savedDraft.customAccount || '');

  useEffect(() => {
    const draft = { guestName, guestPax, customAccount, lines, query, category };
    try {
      window.sessionStorage.setItem(BILLING_DRAFT_KEY, JSON.stringify(draft));
    } catch (error) {
      // Storage can be unavailable in private mode. The page still works.
    }
  }, [guestName, guestPax, customAccount, lines, query, category]);

  useEffect(() => {
    if (!data) return;
    setLines((current) => current.map((line) => {
      if (line.kind === 'inventory') {
        const item = (data.items || []).find((entry) => `inventory:${entry.id}` === line.key);
        if (!item) return null;
        const stock = Number(item.current_stock);
        if (stock <= 0) return null;
        return {
          ...line,
          name: item.name,
          category: item.category,
          unit: item.unit_of_measure,
          price: Number(item.billing_price),
          stock,
          quantity: Math.min(Math.max(1, line.quantity), stock)
        };
      }
      const service = (data.services || []).find((entry) => `service:${entry.name}` === line.key);
      const perGuest = Boolean(service.charge_per_guest);
      return service ? {
        ...line,
        name: service.name,
        category: 'Services',
        price: Number(service.price),
        perGuest,
        quantity: perGuest ? Math.max(1, Number(guestPax) || 1) : line.quantity
      } : null;
    }).filter(Boolean));
  }, [data]);

  useEffect(() => {
    const pax = Math.max(1, Math.min(100000, Number(guestPax) || 1));
    setLines((current) => current.map((line) =>
      line.kind === 'service' && line.perGuest
        ? { ...line, quantity: pax }
        : line
    ));
  }, [guestPax]);

  if (!data) return <div className="loading">Loading guest billing…</div>;

  const clearDraft = () => {
    setLines([]);
    setQuery('');
    setCategory('ALL');
    setGuestName('');
    setGuestPax('1');
    setCustomAccount('');
    try { window.sessionStorage.removeItem(BILLING_DRAFT_KEY); } catch (error) { /* ignore */ }
  };

  const catalog = [
    ...(data.services || []).map((service) => ({
      key: `service:${service.name}`,
      kind: 'service',
      ref: service.name,
      name: service.name,
      category: 'Services',
      unit: 'unit',
      price: Number(service.price),
      stock: null,
      perGuest: Boolean(service.charge_per_guest)
    })),
    ...(data.items || []).map((item) => ({
      key: `inventory:${item.id}`,
      kind: 'inventory',
      ref: String(item.id),
      name: item.name,
      category: item.category,
      unit: item.unit_of_measure,
      price: Number(item.billing_price),
      stock: Number(item.current_stock)
    }))
  ];
  const categories = ['ALL', ...Array.from(new Set(catalog.map((entry) => entry.category)))];
  const visibleCatalog = catalog.filter((entry) =>
    (category === 'ALL' || entry.category === category)
    && `${entry.name} ${entry.category}`.toLowerCase().includes(query.toLowerCase())
  );
  const addLine = (entry) => {
    if (entry.kind === 'inventory' && entry.stock <= 0) return;
    const pax = Math.max(1, Math.min(100000, Number(guestPax) || 1));
    setLines((current) => {
      const existing = current.find((line) => line.key === entry.key);
      if (existing) {
        if (entry.perGuest) return current;
        if (entry.kind === 'inventory' && existing.quantity >= entry.stock) return current;
        return current.map((line) => line.key === entry.key ? { ...line, quantity: line.quantity + 1 } : line);
      }
      return [...current, { ...entry, quantity: entry.perGuest ? pax : 1 }];
    });
  };
  const updateQuantity = (key, value) => setLines((current) => current.map((line) => {
    if (line.key !== key || line.perGuest) return line;
    const max = line.kind === 'inventory' ? line.stock : 100000;
    const parsed = Number(value);
    const quantity = Math.max(1, Math.min(max, Number.isFinite(parsed) ? Math.floor(parsed) : 1));
    return { ...line, quantity };
  }));
  const removeLine = (key) => setLines((current) => current.filter((line) => line.key !== key));
  const lineAmount = (line) => line.price * line.quantity;
  const total = lines.reduce((sum, line) => sum + (Number.isFinite(lineAmount(line)) ? lineAmount(line) : 0), 0);

  const catalogGroups = [
    { label: 'Services', entries: visibleCatalog.filter((entry) => entry.kind === 'service') },
    { label: 'Store items', entries: visibleCatalog.filter((entry) => entry.kind === 'inventory') }
  ].filter((group) => group.entries.length);

  return <section className="page-content billing-page">
    <PortalHeader title="Guest billing" description="Build one bill from services and billable store items. Stock is checked and deducted when the bill is created." actions={<button className="secondary-button" onClick={() => navigate('/')}>Back to overview</button>} />
    <form action="/create_bill" method="post" onSubmit={onSubmit} className="billing-page-form">
      <div className="billing-page-grid">
        <div className="billing-page-main">
          <section className="section-card">
            <div className="section-title"><div><h2>Guest details</h2><p>Who is being billed and how they will pay</p></div></div>
            <div className="billing-details-grid billing-details-compact">
              <label className="billing-name">Guest or customer name<input name="customer_name" maxLength="120" value={guestName} onChange={(event) => setGuestName(event.target.value)} required placeholder="Guest name" /></label>
              <label>Guests or pax<input name="guest_pax" type="number" min="1" step="1" value={guestPax} onChange={(event) => setGuestPax(event.target.value)} required /></label>
              <label className="billing-account">Custom M-Pesa account (optional)<input name="mpesa_account" maxLength="50" value={customAccount} onChange={(event) => setCustomAccount(event.target.value)} placeholder="Use service or item account" /></label>
            </div>
            <p className="billing-details-help">Guest count prints on the bill. Per-guest services use this quantity automatically; flat fees and store items keep their own quantity.</p>
          </section>

          <section className="section-card">
            <div className="section-title"><div><h2>Item catalogue</h2><p>Services and billable store items</p></div><label className="catalog-search"><Search size={16} /><input value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Search items" /></label></div>
            <div className="tabs billing-category-tabs">{categories.map((name) => <button key={name} type="button" className={category === name ? 'tab-current' : ''} onClick={() => setCategory(name)}>{name === 'ALL' ? 'All' : name}</button>)}</div>
            <div className="billing-catalog-list">
              {catalogGroups.length ? catalogGroups.map((group) => <div className="billing-catalog-group" key={group.label}>
                <h3>{group.label}<span>{group.entries.length}</span></h3>
                {group.entries.map((entry) => <div className={`billing-catalog-row ${entry.kind === 'inventory' && entry.stock <= 0 ? 'billing-catalog-unavailable' : ''}`} key={entry.key}>
                  <div><strong>{entry.name}</strong><small>{entry.kind === 'inventory' ? `${entry.stock} ${entry.unit} available` : entry.perGuest ? 'Per guest' : 'Flat rate'}</small></div>
                  <span className="billing-catalog-price">{currency.format(entry.price)}</span>
                  <button type="button" className="secondary-button" disabled={entry.kind === 'inventory' && entry.stock <= 0} onClick={() => addLine(entry)}>{entry.kind === 'inventory' && entry.stock <= 0 ? 'Out of stock' : 'Add'}</button>
                </div>)}
              </div>) : <p className="muted catalog-empty">No matching items. Set a guest billing price on a store item to add it here.</p>}
            </div>
          </section>
        </div>

        <aside className="billing-summary section-card">
          <div className="section-title"><div><h2>Current bill</h2><p>{lines.length} line{lines.length === 1 ? '' : 's'}</p></div></div>
          <div className="billing-summary-body">
            <div className="billing-summary-guest">
              <div><span>Guest</span><strong>{guestName || 'No guest name'}</strong></div>
              <div><span>Pax</span><strong>{guestPax || 1}</strong></div>
              <div><span>M-Pesa</span><strong>{customAccount || 'Service account'}</strong></div>
            </div>
            <div className="billing-current-lines">
              {lines.length ? lines.map((line) => <div className="current-bill-line" key={line.key}>
                <input type="hidden" name="line_kind[]" value={line.kind} />
                <input type="hidden" name="line_ref[]" value={line.ref} />
                <div className="current-bill-line-head"><div><strong>{line.name}</strong><small>{line.kind === 'inventory' ? `${line.stock} ${line.unit} available` : line.perGuest ? 'Per guest' : 'Flat rate'}</small></div><button type="button" className="text-button danger-text" onClick={() => removeLine(line.key)}>Remove</button></div>
                <div className="current-bill-line-controls">
                  {line.kind === 'service' && line.perGuest ? <div className="billing-qty-fixed"><span>Qty</span><strong>{line.quantity} pax</strong><input type="hidden" name="quantity[]" value={line.quantity} /></div> : <label>Qty<input name="quantity[]" type="number" min="1" max={line.kind === 'inventory' ? line.stock : 100000} step="1" value={line.quantity} onChange={(event) => updateQuantity(line.key, event.target.value)} required /></label>}
                  <strong className="current-bill-line-total">{currency.format(lineAmount(line))}</strong>
                </div>
              </div>) : <p className="billing-empty"><strong>No items yet</strong><span>Add a service or store item to start the bill.</span></p>}
            </div>
            <div className="billing-summary-total"><span>Total</span><strong>{currency.format(total)}</strong></div>
            <button className="primary-button" type="submit" disabled={!lines.length}>Create bill <CircleDollarSign size={16} /></button>
            <button className="secondary-button" type="button" onClick={() => navigate('/')}>Cancel</button>
            {(guestName || lines.length || customAccount) && <button className="text-button danger-text" type="button" onClick={clearDraft}>Clear draft</button>}
            <p className="muted">Draft saved on this device. Stock is deducted when the bill is created. Voiding a pending bill restores it.</p>
          </div>
        </aside>
      </div>
    </form>

    <section className="section-card">
      <div className="section-title"><div><h2>Recent bills</h2><p>Latest guest bills across services and store items</p></div></div>
      <DataTable headers={['Bill', 'Guest', 'Services', 'Guests', 'Amount', 'Status']}>
        {data.transactions.length ? data.transactions.map((transaction) => <tr key={transaction.id}><td><a className="text-button" href={`/invoice/${transaction.id}`}>{transaction.id}</a><small>{transaction.date}</small></td><td>{transaction.customer_name}</td><td>{transaction.service_summary}</td><td>{transaction.guest_pax || 1}</td><td>{currency.format(Number(transaction.amount))}</td><td><Status value={transaction.status} /></td></tr>) : <EmptyRow columns={6} text="No guest bills yet." />}
      </DataTable>
    </section>
  </section>;
}

function ServicesPage({ data, onSubmit }) {
  const [editing, setEditing] = useState(null);
  if (!data) return <div className="loading">Loading service rates…</div>;
  const services = data.services || [];
  const closeEditor = () => setEditing(null);
  return <section className="page-content"><PortalHeader title="Service pricing" description="Manage billing categories and unit rates; existing bills retain their recorded amounts." actions={<a className="secondary-button" href="/">Back to overview</a>}/>
    <section className="section-card"><div className="section-title"><div><span className="section-index">01</span><div><h2>Add service</h2><p>New services become available in the guest billing form. The account number is shown on M-Pesa payment instructions.</p></div></div></div><form action="/manage_services" method="post" onSubmit={onSubmit} className="portal-form"><input type="hidden" name="action" value="add"/><FormField label="Service name" name="service_name" maxLength="100" required/><FormField label="Account number" name="account_number" maxLength="50" placeholder="e.g. GUEST"/><FormField label="Price per unit (KSh)" name="price" type="number" min="0.01" step="0.01" required/><label className="service-per-guest"><input type="checkbox" name="charge_per_guest"/> Charge per guest</label><button className="primary-button"><Plus size={15}/> Add service</button></form></section>
    <section className="section-card"><div className="section-title"><div><span className="section-index">02</span><div><h2>Active service rates</h2><p>Leave the account number blank to use the bill number on the payment instruction.</p></div></div></div>
      <DataTable headers={['Service', 'M-Pesa account', { label: 'Price', num: true }, 'Charged', 'Actions']} empty="No services are priced yet.">
        {services.map((service) => <tr key={service.name}>
          <td><strong>{service.name}</strong></td>
          <td>{service.account_number ? <span className="mono">{service.account_number}</span> : <span className="muted">Bill number</span>}</td>
          <td className="num">{currency.format(Number(service.price))}</td>
          <td>{service.charge_per_guest ? 'Per guest' : 'Flat rate'}</td>
          <td><button type="button" className="text-button row-action-trigger" onClick={() => setEditing(service)}>Edit<ChevronDown size={13}/></button></td>
        </tr>)}
      </DataTable>
    </section>
    {editing && <Modal title={`Edit ${editing.name}`} description="Changes apply to new bills only." onClose={closeEditor}>
      <form action="/manage_services" method="post" onSubmit={(event) => { onSubmit(event).then((saved) => { if (saved) closeEditor(); }); }} className="form-grid">
        <input type="hidden" name="action" value="update"/>
        <input type="hidden" name="old_name" value={editing.name}/>
        <FormSection title="Service details" description="Shown in guest billing and on M-Pesa instructions">
          <FormField label="Service name" name="new_name" maxLength="100" defaultValue={editing.name} required/>
          <FormField label="M-Pesa account number" name="account_number" maxLength="50" defaultValue={editing.account_number || ''} placeholder="e.g. GUEST"/>
          <FormField label="Price per unit (KSh)" name="price" type="number" min="0.01" step="0.01" defaultValue={editing.price} required/>
          <label className="service-per-guest full"><input type="checkbox" name="charge_per_guest" defaultChecked={editing.charge_per_guest}/> Charge per guest</label>
        </FormSection>
        <ModalActions onCancel={closeEditor} submitLabel="Save changes"/>
      </form>
      <div className="modal-danger">
        <p>Removing this service only affects future bills. Bills already issued keep their recorded amount.</p>
        <form action="/manage_services" method="post" onSubmit={(event) => { void confirmAndSubmit(event, onSubmit, { title: `Remove ${editing.name}?`, message: 'It will no longer appear in future billing choices. Existing bills remain unchanged.', confirmLabel: 'Remove service', destructive: true }, closeEditor); }}>
          <input type="hidden" name="action" value="delete"/>
          <input type="hidden" name="service_name" value={editing.name}/>
          <button className="text-button danger-text">Remove service</button>
        </form>
      </div>
    </Modal>}
  </section>;
}

function TransfersPage({ data, role, user, navigate, onSubmit }) {
  const [rows, setRows] = useState([{ id: 0 }]);
  const [originName, setOriginName] = useState('');
  const [view, setView] = useState('custody');
  const [transferFormOpen, setTransferFormOpen] = useState(false);
  const [returnTransferId, setReturnTransferId] = useState(null);
  const [returnRows, setReturnRows] = useState([]);
  const [returnNotes, setReturnNotes] = useState('');
  const [recoveryTransferId, setRecoveryTransferId] = useState(null);

  if (!data) return <div className="loading">Loading asset transfer register…</div>;

  const defaultOrigin = (data.locations || []).find((location) => location.name === 'Main Store')?.name || (data.locations || [])[0]?.name || '';
  const selectedOrigin = originName || defaultOrigin;
  const originLocation = (data.locations || []).find((location) => location.name === selectedOrigin);
  const availableTransferItems = (data.inventory_items || []).filter((item) => {
    if (!item.is_active) return false;
    if (!originLocation) return true;
    return Number(item.location_balances?.[String(originLocation.id)] || 0) > 0;
  });
  const activeTransfers = data.transfers.filter((transfer) => ['Active', 'Discrepancy'].includes(transfer.status));
  const historyTransfers = data.transfers.filter((transfer) => !['Active', 'Discrepancy'].includes(transfer.status));
  const returnTransfer = data.transfers.find((transfer) => transfer.id === returnTransferId);
  const recoveryTransfer = data.transfers.find((transfer) => transfer.id === recoveryTransferId);
  const returnHasDiscrepancy = returnRows.some((row) => Number(row.sent) - Number(row.good || 0) - Number(row.damaged || 0) > 0 || Number(row.damaged || 0) > 0);
  const returnQuantityInvalid = returnRows.some((row) => {
    const good = Number(row.good || 0);
    const damaged = Number(row.damaged || 0);
    return good < 0 || damaged < 0 || good + damaged > Number(row.sent);
  });
  const returnNotesMissing = returnHasDiscrepancy && !returnNotes.trim();
  const returnInvalid = returnQuantityInvalid || returnNotesMissing;

  const openReturn = (transfer) => {
    setReturnTransferId(transfer.id);
    setReturnRows(transfer.items.map((item, index) => ({
      index,
      name: item.name,
      sent: Number(item.sent),
      good: Number(item.returned_good || 0),
      damaged: Number(item.damaged || 0)
    })));
    setReturnNotes('');
  };
  const updateReturn = (index, field, value) => setReturnRows((current) => current.map((row) => {
    if (row.index !== index) return row;
    const next = { ...row, [field]: value };
    const sent = Number(row.sent);
    let good = Math.max(0, Math.min(sent, Number(next.good) || 0));
    let damaged = Math.max(0, Math.min(sent, Number(next.damaged) || 0));
    if (good + damaged > sent) {
      if (field === 'damaged') {
        good = Math.max(0, sent - damaged);
      } else {
        damaged = Math.max(0, sent - good);
      }
    }
    return { ...next, good, damaged };
  }));
  const recoveryItems = (recoveryTransfer?.items || []).filter((item) => Number(item.damaged || 0) + Number(item.missing || 0) > 0);
  const recoveryTotal = recoveryItems.reduce((sum, item) => sum + Number(item.recovery_value || 0), 0);

  const transferCard = (transfer) => <article className="transfer-card" key={transfer.id}>
    <header className="transfer-card-head">
      <div className="transfer-identity"><span className="type-pill">Asset transfer</span><strong>{transfer.id}</strong><small>{transfer.date_sent}</small></div>
      <div className="transfer-route"><span>{transfer.origin}</span><ArrowLeftRight size={15} /><strong>{transfer.destination}</strong><small>{transfer.department || 'General'} · Requested by {transfer.requested_by}; custodian {transfer.custodian}</small></div>
      <div className="transfer-status"><Status value={transfer.status} />{transfer.is_overdue && <span className="transfer-overdue">Overdue</span>}<small>Due {transfer.return_date}</small></div>
    </header>
    <div className="transfer-card-body">
      <div className="transfer-card-items"><span className="doc-label">Items</span>{transfer.items.map((item) => <div className="transfer-item-line" key={`${transfer.id}-${item.name}`}><strong>{item.name}</strong><span>Sent {item.sent} · Good {item.returned_good} · Damaged {item.damaged} · Missing {item.missing}</span></div>)}</div>
      <div className="transfer-card-meta"><p>Requester: <strong>{transfer.requested_by}</strong></p><p>Custodian: <strong>{transfer.custodian}</strong></p><p>Approved: <strong>{transfer.approved_by || '—'}</strong></p><p>Reconciled: <strong>{transfer.reconciled_by || '—'}</strong></p>{transfer.discrepancy_notes && transfer.discrepancy_notes !== 'N/A' && <p className="rejection-note">{transfer.discrepancy_notes}</p>}</div>
    </div>
    <footer className="transfer-card-foot">
      <div className="transfer-recovery">{transfer.recovery_receivable_id ? <a className="text-button success-text" href="/recovery_receivables">Receivable {transfer.recovery_receivable_reference}</a> : transfer.recovery_bill_id ? <span className="muted">Recovery bill {transfer.recovery_bill_id}</span> : null}</div>
      <div className="transfer-actions">
        <RowActionMenu label="Slips" title="Transfer slips"><a className="menu-item" href={`/transfer_slip/${transfer.id}`} target="_blank" rel="noreferrer">Dispatch slip</a>{['Fully Returned', 'Discrepancy', 'Resolved', 'Resolved & Paid'].includes(transfer.status) && <a className="menu-item" href={`/transfer_return_slip/${transfer.id}`} target="_blank" rel="noreferrer">Return slip</a>}</RowActionMenu>
        {transfer.status === 'Active' && role === 'admin' && transfer.approved_by !== user && transfer.reconciled_by !== user && <button type="button" className="secondary-button" onClick={() => openReturn(transfer)}>Record return</button>}
        {transfer.status === 'Active' && role === 'admin' && (transfer.approved_by === user || transfer.reconciled_by === user) && <span className="muted">Different administrator required</span>}
        {transfer.status === 'Discrepancy' && role === 'admin' && transfer.reconciled_by !== user && !transfer.recovery_receivable_reference && !transfer.recovery_bill_id && <button type="button" className="secondary-button" onClick={() => setRecoveryTransferId(transfer.id)}>Raise recovery</button>}
      </div>
    </footer>
  </article>;

  return <section className="page-content">
    <PortalHeader title="Asset transfers and reconciliation" description="Dispatch durable assets, reconcile returns, and recover shortages or damage." actions={<><a href="/expenses" className="secondary-button">Procurement and recovery</a>{role === 'admin' && <button type="button" className="primary-button" onClick={() => setTransferFormOpen(true)}><Plus size={16}/> New transfer</button>}</>} />
    <div className="metric-grid"><Metric icon={ArrowLeftRight} color="blue" label="Open transfers" value={data.active_count} detail="Awaiting return or recovery" onClick={() => navigate('/transfers')} /><Metric icon={Activity} color="red" label="Overdue / discrepancies" value={data.overdue_count + data.discrepancy_count} detail="Requires follow-up" onClick={() => navigate('/transfers')} /><Metric icon={ClipboardList} color="green" label="Tracked movements" value={data.transfers.length} detail="All recorded dispatches" onClick={() => navigate('/transfers')} /><Metric icon={CircleDollarSign} color="amber" label="Recovery cases" value={data.transfers.filter((t) => t.recovery_bill_id || t.recovery_receivable_reference).length} detail="Receivables linked" onClick={() => navigate('/transfers')} /></div>
    <div className="transfer-view-tabs" role="tablist" aria-label="Asset transfer views">{[['custody', 'Custody', activeTransfers.length], ['history', 'History', historyTransfers.length]].map(([id, label, count]) => <button key={id} type="button" role="tab" aria-selected={view === id} className={view === id ? 'transfer-view-current' : ''} onClick={() => setView(id)}>{label}<span>{count}</span></button>)}</div>

    {view === 'custody' && <section className="section-card">
      <div className="section-title"><div><span className="section-index">01</span><div><h2>Assets in custody</h2><p>Active transfers and discrepancies awaiting recovery</p></div></div></div>
      <div className="transfer-list">{activeTransfers.length ? activeTransfers.map(transferCard) : <div className="empty-row">No assets are currently in custody.</div>}</div>
    </section>}

    {view === 'history' && <section className="section-card">
      <div className="section-title"><div><span className="section-index">01</span><div><h2>Transfer history</h2><p>Fully returned and resolved transfers</p></div></div></div>
      <DataTable headers={['Transfer', 'Destination', 'Custodian', 'Sent', 'Status', 'Recovery', 'Actions']} empty="No completed transfers yet.">
        {historyTransfers.map((transfer) => <tr key={transfer.id}>
          <td><strong className="mono">{transfer.id}</strong><small>{transfer.department || 'General'}</small></td>
          <td>{transfer.destination}<small>From {transfer.origin}</small></td>
          <td>{transfer.custodian}</td>
          <td>{formatDate(transfer.date_sent)}</td>
          <td><Status value={transfer.status} /></td>
          <td>{transfer.recovery_receivable_reference ? <a className="text-button success-text" href="/recovery_receivables">{transfer.recovery_receivable_reference}</a> : <span className="muted">—</span>}</td>
          <td><RowActionMenu title={`Transfer ${transfer.id}`}>
            <a className="menu-item" href={`/transfer_slip/${transfer.id}`} target="_blank" rel="noreferrer">Dispatch slip</a>
            <a className="menu-item" href={`/transfer_return_slip/${transfer.id}`} target="_blank" rel="noreferrer">Return slip</a>
            {transfer.recovery_receivable_reference && <a className="menu-item success-text" href="/recovery_receivables">Recovery {transfer.recovery_receivable_reference}</a>}
            {transfer.discrepancy_notes && transfer.discrepancy_notes !== 'N/A' && <p className="popup-note">{transfer.discrepancy_notes}</p>}
          </RowActionMenu></td>
        </tr>)}
      </DataTable>
    </section>}

    {transferFormOpen && <Modal wide title="Log a multi-item transfer" description="Only items available at the selected origin can be dispatched." onClose={() => setTransferFormOpen(false)}>
      {role === 'admin' ? <form action="/create_transfer" method="post" onSubmit={onSubmit} className="transfer-form">
        <div className="transfer-items"><div className="section-title"><strong>Items</strong><button type="button" className="secondary-button" onClick={() => setRows([...rows, { id: Date.now() }])}><Plus size={14}/> Add item</button></div>
          {rows.map((row) => <div className="portal-form transfer-item" key={row.id}><label>Durable item<select name="item_id[]" required defaultValue=""><option value="">Select durable item</option>{availableTransferItems.map((item) => { const quantity = Number(item.location_balances?.[String(originLocation?.id)] || 0); return <option key={item.id} value={item.id}>{item.name} ({quantity || item.current_stock} {item.unit_of_measure} at {selectedOrigin || 'origin'})</option>; })}</select></label><FormField label="Quantity" name="qty_sent[]" type="number" min="0.001" step="0.001" defaultValue="1" required/>{rows.length > 1 && <button type="button" className="text-button danger-text" onClick={() => setRows(rows.filter((item) => item.id !== row.id))}>Remove</button>}</div>)}
        </div>
        <div className="portal-form"><label>Origin<select name="origin" required value={selectedOrigin} onChange={(event) => { setOriginName(event.target.value); setRows([{ id: Date.now() }]); }}>{(data.locations || []).filter((location) => location.is_active).map((location) => <option key={location.id} value={location.name}>{location.name}</option>)}</select></label><FormField label="Destination" name="destination" required/><label>Destination department (optional)<select name="department_id" defaultValue=""><option value="">No department</option>{data.departments.map((dept) => <option key={dept.id} value={dept.id}>{dept.name}</option>)}</select></label><FormField label="Requested by" name="requested_by" required/><FormField label="Custodian / transporter" name="custodian" required/><FormField label="Expected return date" name="return_date" type="date" min={data.today} required/><button type="button" className="secondary-button" onClick={() => setTransferFormOpen(false)}>Cancel</button><button className="primary-button">Generate dispatch slip</button></div>
      </form> : <p className="muted">An administrator must authorize dispatches.</p>}
    
    </Modal>}

    {returnTransfer && <Modal wide title={`Record return for ${returnTransfer.id}`} description="Enter the good and damaged quantity for each item. Missing quantity is calculated." onClose={() => setReturnTransferId(null)}>
      <form action={`/return_transfer/${returnTransfer.id}`} method="post" onSubmit={onSubmit} className="return-form">
        <div className="return-lines">{returnRows.map((row) => { const missing = Number(row.sent) - Number(row.good || 0) - Number(row.damaged || 0); return <div className="return-line" key={row.index}><div><strong>{row.name}</strong><small>Sent {row.sent}</small></div><label>Good<input name={`good_${row.index}`} type="number" min="0" max={row.sent} step="0.001" value={row.good} onChange={(event) => updateReturn(row.index, 'good', event.target.value)} required/></label><label>Damaged<input name={`damaged_${row.index}`} type="number" min="0" max={row.sent} step="0.001" value={row.damaged} onChange={(event) => updateReturn(row.index, 'damaged', event.target.value)} required/></label><div className={missing > 0 ? 'return-missing return-missing-alert' : 'return-missing'}><span>Missing</span><strong>{missing > 0 ? missing : 0}</strong></div></div>; })}</div>
        {returnQuantityInvalid && <div className="alert alert-error" role="alert">Good and damaged quantities cannot exceed the sent quantity.</div>}
        {returnNotesMissing && <div className="alert alert-error" role="alert">Add a discrepancy note to record damaged or missing items.</div>}
        <label className={returnNotesMissing ? 'return-notes return-notes-required' : 'return-notes'}>Discrepancy notes{returnHasDiscrepancy ? ' (required)' : ' (optional)'}<input name="discrepancy_notes" maxLength="2000" value={returnNotes} onChange={(event) => setReturnNotes(event.target.value)} placeholder="Explain damage or shortage" required={returnHasDiscrepancy} /></label>
        <div className="modal-actions full"><button type="button" className="secondary-button" onClick={() => setReturnTransferId(null)}>Cancel</button><button type="submit" className="primary-button" disabled={returnInvalid}>Save return</button></div>
      </form>
    </Modal>}

    {recoveryTransfer && <Modal title={`Raise recovery for ${recoveryTransfer.id}`} description="Create a receivable for damaged or missing items." onClose={() => setRecoveryTransferId(null)}>
      <form action={`/create_recovery_bill/${recoveryTransfer.id}`} method="post" onSubmit={onSubmit} className="return-form">
        <div className="recovery-summary"><span>Affected items</span>{recoveryItems.map((item) => <div className="transfer-item-line" key={item.name}><strong>{item.name}</strong><span>{Number(item.damaged || 0) + Number(item.missing || 0)} affected · {currency.format(Number(item.recovery_value || 0))}</span></div>)}<div className="recovery-total"><span>Recovery total</span><strong>{currency.format(recoveryTotal)}</strong></div></div>
        <div className="modal-actions full"><button type="button" className="secondary-button" onClick={() => setRecoveryTransferId(null)}>Cancel</button><button type="submit" className="primary-button">Create receivable</button></div>
      </form>
    </Modal>}
  </section>;
}

const ATTENDANCE_STATUSES = ['PRESENT', 'ABSENT', 'LATE', 'LEAVE'];
const ATTENDANCE_STATUS_LABELS = { PRESENT: 'Present', ABSENT: 'Absent', LATE: 'Late', LEAVE: 'Leave' };
const ATTENDANCE_STATUS_SHORT = { PRESENT: 'P', ABSENT: 'A', LATE: 'L', LEAVE: 'V' };

function localIsoDate(value) {
  return `${value.getFullYear()}-${String(value.getMonth() + 1).padStart(2, '0')}-${String(value.getDate()).padStart(2, '0')}`;
}

function shiftLocalDate(isoDate, offset) {
  const [year, month, day] = isoDate.split('-').map(Number);
  return localIsoDate(new Date(year, month - 1, day + offset));
}

function currentMonthValue() {
  return localIsoDate(new Date()).slice(0, 7);
}

function shiftMonth(monthValue, delta) {
  const [year, month] = monthValue.split('-').map(Number);
  const shifted = new Date(year, month - 1 + delta, 1);
  return `${shifted.getFullYear()}-${String(shifted.getMonth() + 1).padStart(2, '0')}`;
}

function attendanceRowsFrom(data) {
  const rows = {};
  for (const staff of data?.staff || []) {
    const saved = staff.attendance;
    const status = saved?.status || '';
    rows[staff.id] = {
      status,
      hours: saved?.hours_worked ?? (status && !['ABSENT', 'LEAVE'].includes(status) ? 8 : 0),
      offDay: Boolean(saved?.is_off_day_work),
      holiday: Boolean(saved?.is_holiday_work),
      notes: saved?.notes || ''
    };
  }
  return rows;
}

function AttendanceCellEditor({ cell, onClose, onSave }) {
  const record = cell.record;
  const [status, setStatus] = useState(record?.status || 'PRESENT');
  const [hours, setHours] = useState(record?.hours_worked ?? 8);
  const [offDay, setOffDay] = useState(Boolean(record?.is_off_day_work));
  const [holiday, setHoliday] = useState(Boolean(record?.is_holiday_work));
  const [notes, setNotes] = useState(record?.notes || '');
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');

  const chooseStatus = (nextStatus) => {
    setStatus(nextStatus);
    if (nextStatus === 'ABSENT' || nextStatus === 'LEAVE') setHours(0);
    else if (!Number(hours)) setHours(8);
  };
  const submit = async (event) => {
    event.preventDefault();
    setSaving(true);
    setError('');
    try {
      await onSave({
        date: cell.date,
        staff_id: cell.staff.id,
        status,
        hours_worked: Number(hours),
        is_off_day_work: offDay,
        is_holiday_work: holiday,
        notes
      });
    } catch (saveError) {
      setError(saveError.message);
      setSaving(false);
    }
  };
  const clear = async () => {
    if (!(await confirmDialog({ title: 'Clear attendance record?', message: `Clear the attendance record for ${cell.staff.name} on ${cell.date}?`, confirmLabel: 'Clear record', destructive: true }))) return;
    setSaving(true);
    setError('');
    try {
      await onSave({ date: cell.date, staff_id: cell.staff.id, action: 'delete' });
    } catch (clearError) {
      setError(clearError.message);
      setSaving(false);
    }
  };
  const prettyDate = new Date(`${cell.date}T00:00:00`).toLocaleDateString('en-GB', {
    weekday: 'long', day: 'numeric', month: 'long', year: 'numeric'
  });

  return (
    <Modal
      title={`${cell.staff.name} · ${prettyDate}`}
      description={`${cell.staff.id} · ${cell.staff.department}`}
      onClose={onClose}
    >
      <form onSubmit={submit} className="attendance-cell-form">
        <div className="attendance-cell-statuses" role="group" aria-label="Attendance status">
          {ATTENDANCE_STATUSES.map((option) => (
            <button
              key={option}
              type="button"
              className={`attendance-cell-option ${status === option ? 'attendance-cell-option-active' : ''}`}
              onClick={() => chooseStatus(option)}
            >
              {ATTENDANCE_STATUS_LABELS[option]}
            </button>
          ))}
        </div>
        <div className="form-grid attendance-cell-fields">
          <label>Hours worked
            <input type="number" min="0" max="24" step="0.25" value={hours} onChange={(event) => setHours(event.target.value)} required />
          </label>
          <label className="attendance-cell-check">
            <input type="checkbox" checked={offDay} onChange={(event) => setOffDay(event.target.checked)} />
            Off-day work
          </label>
          <label className="attendance-cell-check">
            <input type="checkbox" checked={holiday} onChange={(event) => setHoliday(event.target.checked)} />
            Holiday work
          </label>
          <label className="full">Notes
            <input type="text" value={notes} onChange={(event) => setNotes(event.target.value)} placeholder="Optional note" />
          </label>
        </div>
        {error && <div className="attendance-feedback attendance-feedback-error" role="alert">{error}</div>}
        <div className="modal-actions full attendance-cell-actions">
          {record && <button type="button" className="text-button danger-text" onClick={clear} disabled={saving}>Clear record</button>}
          <span className="attendance-cell-actions-spacer" />
          <button type="button" className="secondary-button" onClick={onClose} disabled={saving}>Cancel</button>
          <button type="submit" className="primary-button" disabled={saving}>{saving ? 'Saving…' : 'Save attendance'}</button>
        </div>
      </form>
    </Modal>
  );
}

function AttendancePage({ data, navigate, onSubmit }) {
  const [rows, setRows] = useState(() => attendanceRowsFrom(data));
  const [search, setSearch] = useState('');
  const [department, setDepartment] = useState('ALL');
  const [exceptionFilter, setExceptionFilter] = useState('ALL');
  const [selectedIds, setSelectedIds] = useState([]);
  const [expandedStaffId, setExpandedStaffId] = useState('');
  const [copyingPrevious, setCopyingPrevious] = useState(false);
  const [dayFeedback, setDayFeedback] = useState('');
  const [updateExisting, setUpdateExisting] = useState(true);
  const [mode, setMode] = useState(() => (
    new URLSearchParams(window.location.search).get('view') === 'day' ? 'day' : 'month'
  ));
  const [month, setMonth] = useState(() => {
    const queryMonth = new URLSearchParams(window.location.search).get('month');
    if (queryMonth && /^\d{4}-\d{2}$/.test(queryMonth)) return queryMonth;
    return (data?.date || currentMonthValue()).slice(0, 7);
  });
  const [monthData, setMonthData] = useState(null);
  const [monthLoading, setMonthLoading] = useState(false);
  const [matrixError, setMatrixError] = useState('');
  const [matrixNotice, setMatrixNotice] = useState('');
  const [editingCell, setEditingCell] = useState(null);
  const todayIso = localIsoDate(new Date());
  const todayMonth = todayIso.slice(0, 7);

  useEffect(() => {
    setRows(attendanceRowsFrom(data));
    setSearch('');
    setDepartment('ALL');
    setExceptionFilter('ALL');
    setSelectedIds([]);
    setExpandedStaffId('');
    setDayFeedback('');
    setUpdateExisting(data?.date === data?.end_date);
  }, [data?.date, data?.end_date, data?.staff]);

  useEffect(() => {
    if (data?.date) setMonth(data.date.slice(0, 7));
  }, [data?.date]);

  useEffect(() => {
    setSearch('');
    setDepartment('ALL');
    setExceptionFilter('ALL');
    setSelectedIds([]);
  }, [mode]);

  useEffect(() => {
    if (mode !== 'month') return undefined;
    let cancelled = false;
    setMonthData(null);
    setMonthLoading(true);
    setMatrixError('');
    const [year, monthNumber] = month.split('-').map(Number);
    const start = localIsoDate(new Date(year, monthNumber - 1, 1));
    const end = localIsoDate(new Date(year, monthNumber, 0));
    getJson(`/api/portal/attendance?date=${start}&end_date=${end}`)
      .then((result) => { if (!cancelled) setMonthData(result); })
      .catch((loadError) => { if (!cancelled) setMatrixError(loadError.message); })
      .finally(() => { if (!cancelled) setMonthLoading(false); });
    return () => { cancelled = true; };
  }, [mode, month]);

  useEffect(() => {
    if (!matrixNotice) return undefined;
    const timeout = window.setTimeout(() => setMatrixNotice(''), 5000);
    return () => window.clearTimeout(timeout);
  }, [matrixNotice]);

  if (!data) return <div className="loading">Loading attendance register…</div>;

  const refreshMonth = async () => {
    const [year, monthNumber] = month.split('-').map(Number);
    const start = localIsoDate(new Date(year, monthNumber - 1, 1));
    const end = localIsoDate(new Date(year, monthNumber, 0));
    setMonthLoading(true);
    try {
      const result = await getJson(`/api/portal/attendance?date=${start}&end_date=${end}`);
      setMonthData(result);
    } catch (loadError) {
      setMatrixError(loadError.message);
    } finally {
      setMonthLoading(false);
    }
  };

  const saveCell = async (payload) => {
    const response = await fetch('/api/hr/attendance/mark', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
    const result = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(result.error || 'Unable to save attendance.');
    setEditingCell(null);
    setMatrixError('');
    setMatrixNotice(result.message || 'Attendance saved.');
    await refreshMonth();
  };

  const staffList = data.staff || [];
  const endDate = data.end_date || data.date;
  const isRange = data.date !== endDate;
  const dates = data.dates || [{ date: data.date, marked: false, count: 0, complete: false }];
  const markedDates = dates.filter((day) => day.marked);
  const unmarkedCount = dates.filter((day) => !day.marked).length;
  const selectedDateMarked = Boolean(
    dates.find((day) => day.date === data.date)?.marked
    || staffList.some((staff) => staff.attendance)
  );
  const departments = [...new Set(
    staffList.map((staff) => staff.department).filter(Boolean)
  )].sort();
  const searchTerm = search.trim().toLowerCase();
  const originalRows = attendanceRowsFrom(data);
  const isModified = (staffId) => {
    const current = rows[staffId];
    const original = originalRows[staffId];
    if (!current || !original) return false;
    return current.status !== original.status
      || Number(current.hours || 0) !== Number(original.hours || 0)
      || Boolean(current.offDay) !== Boolean(original.offDay)
      || Boolean(current.holiday) !== Boolean(original.holiday)
      || (current.notes || '') !== (original.notes || '');
  };
  const matchesFilter = (staff) => {
    const row = rows[staff.id] || { status: '' };
    const matchesException = exceptionFilter === 'ALL'
      || (exceptionFilter === 'UNMARKED' && !row.status)
      || (exceptionFilter === 'EXCEPTIONS' && ['ABSENT', 'LATE'].includes(row.status))
      || (exceptionFilter === 'MODIFIED' && isModified(staff.id));
    return matchesException
      && (department === 'ALL' || staff.department === department)
      && (!searchTerm || `${staff.id} ${staff.name} ${staff.department}`.toLowerCase().includes(searchTerm));
  };
  const visibleIds = new Set(staffList.filter(matchesFilter).map((staff) => staff.id));
  const counts = { PRESENT: 0, ABSENT: 0, LATE: 0, LEAVE: 0, UNMARKED: 0 };
  let totalHours = 0;
  let modifiedCount = 0;
  for (const staff of staffList) {
    const row = rows[staff.id];
    if (!row) continue;
    if (row.status && counts[row.status] !== undefined) counts[row.status] += 1;
    else counts.UNMARKED += 1;
    if (isModified(staff.id)) modifiedCount += 1;
    totalHours += Number(row.hours) || 0;
  }
  const markedCount = staffList.length - counts.UNMARKED;
  const completionPercent = staffList.length ? Math.round((markedCount / staffList.length) * 100) : 0;
  const updateRow = (staffId, patch) => setRows((current) => ({
    ...current,
    [staffId]: { ...current[staffId], ...patch }
  }));
  const changeStatus = (staffId, status) => {
    setRows((current) => {
      const row = current[staffId] || { status: '', hours: 0, offDay: false, holiday: false, notes: '' };
      let hours = row.hours;
      if (status === 'ABSENT' || status === 'LEAVE') hours = 0;
      else if (!Number(hours)) hours = 8;
      return { ...current, [staffId]: { ...row, status, hours } };
    });
  };
  const applyStatusTo = (status, ids) => {
    const targets = new Set(ids);
    if (!targets.size) return;
    setRows((current) => Object.fromEntries(
      Object.entries(current).map(([id, row]) => {
        if (!targets.has(id)) return [id, row];
        const paidHours = status === 'PRESENT' || status === 'LATE';
        return [id, {
          ...row,
          status,
          hours: paidHours ? (Number(row.hours) > 0 ? row.hours : 8) : 0
        }];
      })
    ));
    setDayFeedback('');
  };
  const bulkTargetIds = selectedIds.length ? selectedIds : [...visibleIds];
  const markBulk = (status) => applyStatusTo(status, bulkTargetIds);
  const toggleSelected = (staffId, checked) => {
    setSelectedIds((current) => checked
      ? [...new Set([...current, staffId])]
      : current.filter((id) => id !== staffId));
  };
  const toggleVisibleSelected = (checked) => {
    setSelectedIds((current) => checked
      ? [...new Set([...current, ...visibleIds])]
      : current.filter((id) => !visibleIds.has(id)));
  };
  const allVisibleSelected = visibleIds.size > 0 && [...visibleIds].every((id) => selectedIds.includes(id));
  const copyPreviousDay = async () => {
    if (isRange || copyingPrevious) return;
    const previousDate = shiftLocalDate(data.date, -1);
    setCopyingPrevious(true);
    setDayFeedback('');
    try {
      const result = await getJson(`/api/portal/attendance?date=${previousDate}&end_date=${previousDate}`);
      const previousRows = attendanceRowsFrom(result);
      const copied = staffList.filter((staff) => previousRows[staff.id]?.status).length;
      setRows((current) => {
        const next = { ...current };
        for (const staff of staffList) {
          if (previousRows[staff.id]?.status) next[staff.id] = previousRows[staff.id];
        }
        return next;
      });
      setDayFeedback(copied ? `Copied saved attendance for ${copied} staff from ${previousDate}. Review exceptions before saving.` : `No saved attendance was found for ${previousDate}.`);
    } catch (copyError) {
      setDayFeedback(copyError.message || 'Unable to copy the previous day.');
    } finally {
      setCopyingPrevious(false);
    }
  };
  const resetChanges = () => {
    setRows(attendanceRowsFrom(data));
    setSearch('');
    setDepartment('ALL');
    setExceptionFilter('ALL');
    setSelectedIds([]);
    setExpandedStaffId('');
    setDayFeedback('');
    setUpdateExisting(!isRange);
  };
  const rangeFullyMarked = isRange && unmarkedCount === 0 && !updateExisting;
  const canSave = staffList.length > 0 && counts.UNMARKED === 0 && !rangeFullyMarked;
  const saveLabel = counts.UNMARKED > 0
    ? `Mark ${counts.UNMARKED} staff to save`
    : isRange
      ? (updateExisting && markedDates.length ? 'Update attendance' : 'Save attendance')
      : (selectedDateMarked ? 'Save changes' : 'Save attendance');

  const [yearNumber, monthNumber] = month.split('-').map(Number);
  const monthStart = new Date(yearNumber, monthNumber - 1, 1);
  const monthEnd = new Date(yearNumber, monthNumber, 0);
  const monthLabel = monthStart.toLocaleDateString('en-GB', { month: 'long', year: 'numeric' });
  const monthCalendar = Array.from({ length: monthEnd.getDate() }, (_, index) => {
    const date = localIsoDate(new Date(yearNumber, monthNumber - 1, index + 1));
    const value = new Date(`${date}T00:00:00`);
    return {
      date,
      day: index + 1,
      weekday: value.toLocaleDateString('en-GB', { weekday: 'narrow' }),
      weekend: [0, 6].includes(value.getDay()),
      today: date === todayIso
    };
  });
  const monthStaff = monthData?.staff || [];
  const visibleMonthStaff = monthStaff.filter(matchesFilter);
  const monthDepartments = [...new Set(
    monthStaff.map((staff) => staff.department).filter(Boolean)
  )].sort();
  const monthEntries = {};
  for (const entry of monthData?.entries || []) {
    monthEntries[`${entry.date}|${entry.staff_id}`] = entry;
  }

  return (
    <section className="page-content attendance-page">
      <PortalHeader
        title="Staff attendance register"
        description="Monthly register with one-click cell editing, daily marking, and payroll-ready totals"
        actions={<><button className="secondary-button" onClick={() => navigate('/hr/staff/add')}><Plus size={15} /> Add staff</button><button className="secondary-button" onClick={() => navigate('/hr/report')}>Payroll report</button></>}
      />
      <section className="section-card">
        <div className="attendance-view-tabs" role="tablist" aria-label="Attendance view">
          <button type="button" role="tab" aria-selected={mode === 'month'} className={`attendance-view-tab ${mode === 'month' ? 'attendance-view-tab-active' : ''}`} onClick={() => setMode('month')}>Month register</button>
          <button type="button" role="tab" aria-selected={mode === 'day'} className={`attendance-view-tab ${mode === 'day' ? 'attendance-view-tab-active' : ''}`} onClick={() => setMode('day')}>Day register</button>
          <span className="attendance-view-hint">{mode === 'month' ? 'Click a staff cell to mark, edit, or clear attendance' : 'Mark or correct one date or a short date range'}</span>
        </div>
        {mode === 'month' ? (
          <div className="attendance-month-view">
            <div className="attendance-month-bar">
              <div className="attendance-month-nav">
                <button type="button" className="secondary-button" onClick={() => setMonth(shiftMonth(month, -1))} aria-label="Previous month">Previous</button>
                <input type="month" value={month} max={todayMonth} onChange={(event) => setMonth(event.target.value || todayMonth)} aria-label="Select month" />
                <button type="button" className="secondary-button" onClick={() => setMonth(shiftMonth(month, 1))} disabled={month >= todayMonth} aria-label="Next month">Next</button>
                <button type="button" className="secondary-button" onClick={() => setMonth(todayMonth)} disabled={month === todayMonth}>This month</button>
              </div>
              <div className="attendance-month-summary">
                <strong>{monthLabel}</strong>
                <span className="muted">{plural(monthStaff.length, 'employee')}</span>
              </div>
            </div>
            <div className="attendance-toolbar attendance-month-toolbar">
              <label className="attendance-search">
                <Search size={15} />
                <input value={search} onChange={(event) => setSearch(event.target.value)} placeholder="Search staff name, ID, or department" aria-label="Search staff" />
              </label>
              <label className="attendance-department">
                <span>Department</span>
                <select value={department} onChange={(event) => setDepartment(event.target.value)} aria-label="Filter by department">
                  <option value="ALL">All departments</option>
                  {monthDepartments.map((name) => <option key={name} value={name}>{name}</option>)}
                </select>
              </label>
            </div>
            {matrixNotice && <div className="attendance-feedback attendance-feedback-success" role="status">{matrixNotice}<button type="button" onClick={() => setMatrixNotice('')} aria-label="Dismiss"><X size={15} /></button></div>}
            {matrixError && <div className="attendance-feedback attendance-feedback-error" role="alert">{matrixError}<button type="button" onClick={() => setMatrixError('')} aria-label="Dismiss"><X size={15} /></button></div>}
            <div className="attendance-legend" aria-label="Attendance key">
              {ATTENDANCE_STATUSES.map((status) => (
                <span key={status}><i className={`attendance-legend-dot attendance-cell-${status.toLowerCase()}`} />{ATTENDANCE_STATUS_LABELS[status]}</span>
              ))}
              <span className="muted">Weekends shaded · flag means off-day or holiday work</span>
            </div>
            {monthLoading && !monthData ? (
              <div className="loading">Loading month register…</div>
            ) : monthData ? (
              <div className="attendance-matrix-wrap">
                <table className="attendance-matrix">
                  <thead>
                    <tr>
                      <th className="attendance-matrix-staff-col">Staff</th>
                      {monthCalendar.map((day) => (
                        <th key={day.date} className={`${day.weekend ? 'attendance-weekend' : ''} ${day.today ? 'attendance-today' : ''}`} title={day.date}>
                          <span>{day.day}</span>
                          <small>{day.weekday}</small>
                        </th>
                      ))}
                      <th className="attendance-matrix-total-col">Totals</th>
                    </tr>
                  </thead>
                  <tbody>
                    {visibleMonthStaff.map((staff) => {
                      let workedDays = 0;
                      let staffHours = 0;
                      for (const day of monthCalendar) {
                        const entry = monthEntries[`${day.date}|${staff.id}`];
                        if (entry && entry.status !== 'ABSENT') {
                          workedDays += 1;
                          staffHours += Number(entry.hours_worked) || 0;
                        }
                      }
                      return (
                        <tr key={staff.id}>
                          <th scope="row" className="attendance-matrix-staff-col">
                            <button type="button" className="text-button" onClick={() => navigate(`/hr/staff/${staff.id}`)}>{staff.name}</button>
                            <small>{staff.id} · {staff.department}</small>
                          </th>
                          {monthCalendar.map((day) => {
                            const entry = monthEntries[`${day.date}|${staff.id}`];
                            const cellClasses = ['attendance-cell'];
                            if (entry) cellClasses.push(`attendance-cell-${String(entry.status).toLowerCase()}`);
                            if (!entry && day.weekend) cellClasses.push('attendance-cell-weekend');
                            if (day.today) cellClasses.push('attendance-cell-today');
                            const hoursValue = entry ? Number(entry.hours_worked) : 0;
                            return (
                              <td key={day.date} className={day.weekend ? 'attendance-weekend-cell' : undefined}>
                                <button
                                  type="button"
                                  className={cellClasses.join(' ')}
                                  disabled={day.date > (monthData.max_date || todayIso)}
                                  onClick={() => setEditingCell({ date: day.date, staff, record: entry })}
                                  title={day.date > (monthData.max_date || todayIso)
                                    ? 'Future dates can only be marked by an administrator within the current month'
                                    : entry
                                    ? `${ATTENDANCE_STATUS_LABELS[entry.status] || entry.status} · ${hoursValue.toFixed(2)} h${entry.notes ? ` · ${entry.notes}` : ''}`
                                    : `Mark attendance for ${staff.name} on ${day.date}`}
                                >
                                  {entry ? (
                                    <><strong>{ATTENDANCE_STATUS_SHORT[entry.status] || String(entry.status).slice(0, 1)}</strong><small>{hoursValue % 1 ? hoursValue.toFixed(1) : hoursValue}h</small></>
                                  ) : <span>·</span>}
                                  {entry && (entry.is_off_day_work || entry.is_holiday_work) && <i className="attendance-cell-flag" aria-label="Off-day or holiday work">!</i>}
                                </button>
                              </td>
                            );
                          })}
                          <td className="attendance-matrix-total-col">
                            <strong>{workedDays}</strong>
                            <small>{staffHours.toFixed(1)} h</small>
                          </td>
                        </tr>
                      );
                    })}
                    {monthStaff.length > 0 && visibleMonthStaff.length === 0 && (
                      <tr><td className="empty-row" colSpan={monthCalendar.length + 2}>No staff match this filter.</td></tr>
                    )}
                    {monthStaff.length === 0 && (
                      <tr><td className="empty-row" colSpan={monthCalendar.length + 2}>No staff records found. Add staff before marking attendance.</td></tr>
                    )}
                  </tbody>
                </table>
              </div>
            ) : null}
          </div>
        ) : (
          <div className="attendance-day-view">
            <div className="attendance-date-nav" aria-label="Date navigation">
              <button type="button" className="secondary-button" onClick={() => navigate(`/hr/attendance?view=day&date=${shiftLocalDate(data.date, -1)}`)} aria-label="Previous day">← Previous day</button>
              <button type="button" className="secondary-button" onClick={() => navigate(`/hr/attendance?view=day&date=${todayIso}`)} disabled={data.date === todayIso}>Today</button>
              <button type="button" className="secondary-button" onClick={() => navigate(`/hr/attendance?view=day&date=${shiftLocalDate(data.date, 1)}`)} disabled={data.date >= todayIso} aria-label="Next day">Next day →</button>
              <span className="attendance-selected-date">{new Date(`${data.date}T00:00:00`).toLocaleDateString('en-GB', { weekday: 'long', day: 'numeric', month: 'long', year: 'numeric' })}</span>
              {!isRange && <button type="button" className="secondary-button" onClick={copyPreviousDay} disabled={copyingPrevious}>{copyingPrevious ? 'Copying…' : 'Copy previous day'}</button>}
            </div>
            {dayFeedback && <p className="attendance-note" role="status">{dayFeedback}</p>}
            <form key={`${data.date}-${endDate}`} method="get" action="/hr/attendance" className="portal-form attendance-date-form">
              <input type="hidden" name="view" value="day" />
              <label>From date<input type="date" name="date" max={data.max_date} defaultValue={data.date} required /></label>
              <label>Through date<input type="date" name="end_date" min={data.date} max={data.max_date} defaultValue={endDate} required /></label>
              <button className="secondary-button">Load dates</button>
            </form>
            <div className="section-title">
              <div>
                <span className="section-index">01</span>
                <div>
                  <h2>Staff register · {data.date}{isRange ? ` through ${endDate}` : ''}</h2>
                  <p>{markedCount} of {plural(staffList.length, 'employee')} marked{selectedDateMarked ? ' · saved date loaded' : ''}{isRange ? ` · ${markedDates.length} of ${dates.length} dates already have records` : ''}</p>
                </div>
              </div>
              {selectedDateMarked && <Status value="SAVED" />}
            </div>
            {isRange && (
              <div className="attendance-dates" aria-label="Dates in selected range">
                {dates.map((day) => (
                  <button key={day.date} type="button" className={`attendance-date-chip ${day.marked ? 'attendance-date-marked' : ''}`} title={`${day.count} of ${staffList.length} staff marked on ${day.date}. Open this date.`} onClick={() => navigate(`/hr/attendance?view=day&date=${day.date}`)}>
                    {day.date.slice(5)}{day.marked ? ' ✓' : ''}
                  </button>
                ))}
              </div>
            )}
            {selectedDateMarked && (
              <p className="attendance-note" role="status">Attendance for {data.date} is already saved. Edit the register below and save to correct it.</p>
            )}
            {isRange && markedDates.length > 0 && (
              <p className="attendance-note">
                {markedDates.length} of {dates.length} dates in this range are already marked. Unmarked dates are filled in; already-marked dates are skipped unless you choose to update them.
              </p>
            )}
            <form method="post" action="/hr/attendance" onSubmit={(event) => { if (canSave) onSubmit(event); else event.preventDefault(); }} className="attendance-form">
              <input type="hidden" name="date" value={data.date} />
              <input type="hidden" name="end_date" value={endDate} />
              {!isRange && <input type="hidden" name="update_existing" value="on" />}
              <div className="attendance-toolbar">
                <label className="attendance-search">
                  <Search size={15} />
                  <input value={search} onChange={(event) => setSearch(event.target.value)} placeholder="Search staff name, ID, or department" aria-label="Search staff" />
                </label>
                <label className="attendance-department">
                  <span>Department</span>
                  <select value={department} onChange={(event) => setDepartment(event.target.value)} aria-label="Filter by department">
                    <option value="ALL">All departments</option>
                    {departments.map((name) => <option key={name} value={name}>{name}</option>)}
                  </select>
                </label>
                <label className="attendance-department">
                  <span>Show</span>
                  <select value={exceptionFilter} onChange={(event) => setExceptionFilter(event.target.value)} aria-label="Filter attendance">
                    <option value="ALL">All staff</option>
                    <option value="UNMARKED">Not marked</option>
                    <option value="EXCEPTIONS">Absent or late</option>
                    <option value="MODIFIED">Modified</option>
                  </select>
                </label>
                <div className="attendance-bulk">
                  <span>{selectedIds.length ? `${selectedIds.length} selected` : `${visibleIds.size} visible`}</span>
                  <button type="button" className="secondary-button" onClick={() => markBulk('PRESENT')} disabled={!bulkTargetIds.length}><Check size={14} /> Mark present</button>
                  <button type="button" className="secondary-button" onClick={() => markBulk('LATE')} disabled={!bulkTargetIds.length}>Late</button>
                  <button type="button" className="secondary-button" onClick={() => markBulk('ABSENT')} disabled={!bulkTargetIds.length}>Absent</button>
                  <button type="button" className="secondary-button" onClick={() => markBulk('LEAVE')} disabled={!bulkTargetIds.length}>Leave</button>
                  <button type="button" className="text-button" onClick={() => applyStatusTo('PRESENT', staffList.map((staff) => staff.id))}>Mark all staff present</button>
                </div>
              </div>
              <div className="attendance-summary" aria-live="polite">
                <div className="attendance-summary-stats">
                  <span className="attendance-stat attendance-stat-present"><strong>{counts.PRESENT}</strong> present</span>
                  <span className="attendance-stat attendance-stat-late"><strong>{counts.LATE}</strong> late</span>
                  <span className="attendance-stat attendance-stat-absent"><strong>{counts.ABSENT}</strong> absent</span>
                  <span className="attendance-stat attendance-stat-leave"><strong>{counts.LEAVE}</strong> on leave</span>
                  <span className="attendance-stat attendance-stat-unmarked"><strong>{counts.UNMARKED}</strong> not marked</span>
                  <span className="attendance-stat"><strong>{modifiedCount}</strong> modified</span>
                  <span className="attendance-stat"><strong>{totalHours.toFixed(2)}</strong> total hours</span>
                </div>
                <div className="attendance-progress" aria-label={`${markedCount} of ${staffList.length} staff marked`}>
                  <span><i style={{ width: `${completionPercent}%` }} /></span>
                  <small>{markedCount} of {staffList.length} marked · {completionPercent}%</small>
                </div>
              </div>
              <div className="table-wrap attendance-day-table-wrap">
                <table className="attendance-day-table">
                  <thead><tr>
                    <th className="attendance-select-cell"><input type="checkbox" checked={allVisibleSelected} onChange={(event) => toggleVisibleSelected(event.target.checked)} aria-label="Select all visible staff" /></th>
                    <th>Staff</th><th>Status</th><th>Hours</th><th><span className="sr-only">Details</span></th>
                  </tr></thead>
                  <tbody>
                    {staffList.map((staff) => {
                      const row = rows[staff.id] || { status: '', hours: 0, offDay: false, holiday: false, notes: '' };
                      const modified = isModified(staff.id);
                      const expanded = expandedStaffId === staff.id;
                      const hoursWarning = row.status && ['ABSENT', 'LEAVE'].includes(row.status) && Number(row.hours) > 0
                        ? 'Absent/leave usually has 0 hours'
                        : row.status && ['PRESENT', 'LATE'].includes(row.status) && !Number(row.hours)
                          ? 'Present/late normally needs hours'
                          : '';
                      return (
                        <React.Fragment key={staff.id}>
                          <tr className={modified ? 'attendance-row-modified' : undefined} hidden={!visibleIds.has(staff.id)}>
                            <td className="attendance-select-cell">
                              <input type="checkbox" checked={selectedIds.includes(staff.id)} onChange={(event) => toggleSelected(staff.id, event.target.checked)} aria-label={`Select ${staff.name}`} />
                            </td>
                            <td>
                              <button type="button" className="text-button" onClick={() => navigate(`/hr/staff/${staff.id}`)}>{staff.name}</button>
                              <small>{staff.id} · {staff.department}{staff.attendance ? ' · Saved' : ''}{modified ? ' · Modified' : ''}</small>
                            </td>
                            <td>
                              <div className="attendance-status-group" role="group" aria-label={`Status for ${staff.name}`}>
                                <input type="hidden" name={`status_${staff.id}`} value={row.status || ''} />
                                {ATTENDANCE_STATUSES.map((status) => <button key={status} type="button" className={`attendance-status-button attendance-status-${status.toLowerCase()} ${row.status === status ? 'attendance-status-selected' : ''}`} aria-pressed={row.status === status} title={ATTENDANCE_STATUS_LABELS[status]} onClick={() => changeStatus(staff.id, status)}>{ATTENDANCE_STATUS_SHORT[status]}<span>{ATTENDANCE_STATUS_LABELS[status]}</span></button>)}
                              </div>
                              {!row.status && <small className="attendance-unmarked">Not marked</small>}
                            </td>
                            <td>
                              <input className="small-input" type="number" name={`hours_${staff.id}`} min="0" max="24" step="0.25" value={row.hours} onChange={(event) => updateRow(staff.id, { hours: event.target.value })} aria-label={`Hours worked by ${staff.name}`} />
                              <div className="attendance-hours-presets" aria-label={`Hour presets for ${staff.name}`}>
                                {[8, 7.5, 4, 0].map((preset) => <button key={preset} type="button" className={Number(row.hours) === preset ? 'attendance-preset-current' : ''} onClick={() => updateRow(staff.id, { hours: preset })}>{preset}h</button>)}
                              </div>
                              {hoursWarning && <small className="attendance-warning">{hoursWarning}</small>}
                            </td>
                            <td>
                              {!expanded && <>
                                <input type="hidden" name={`notes_${staff.id}`} value={row.notes || ''} />
                                {row.offDay && <input type="hidden" name={`off_day_${staff.id}`} value="on" />}
                                {row.holiday && <input type="hidden" name={`holiday_${staff.id}`} value="on" />}
                              </>}
                              <button type="button" className="text-button attendance-details-button" aria-expanded={expanded} onClick={() => setExpandedStaffId(expanded ? '' : staff.id)}>Details <ChevronDown size={14} className={expanded ? 'attendance-chevron-open' : undefined} /></button>
                            </td>
                          </tr>
                          {expanded && (
                            <tr className="attendance-detail-row" hidden={!visibleIds.has(staff.id)}>
                              <td colSpan={5}>
                                <div className="attendance-detail-controls">
                                  <label><input type="checkbox" name={`off_day_${staff.id}`} checked={row.offDay} onChange={(event) => updateRow(staff.id, { offDay: event.target.checked })} /> Off day work</label>
                                  <label><input type="checkbox" name={`holiday_${staff.id}`} checked={row.holiday} onChange={(event) => updateRow(staff.id, { holiday: event.target.checked })} /> Holiday work</label>
                                  <label className="attendance-detail-notes">Notes<input className="notes-input" name={`notes_${staff.id}`} value={row.notes} onChange={(event) => updateRow(staff.id, { notes: event.target.value })} aria-label={`Notes for ${staff.name}`} placeholder="Optional note" /></label>
                                </div>
                              </td>
                            </tr>
                          )}
                        </React.Fragment>
                      );
                    })}
                    {staffList.length > 0 && visibleIds.size === 0 && <tr><td className="empty-row" colSpan={5}>No staff match this filter.</td></tr>}
                    {staffList.length === 0 && <tr><td className="empty-row" colSpan={5}>No staff records yet. Add a staff member before marking attendance.</td></tr>}
                  </tbody>
                </table>
              </div>
              <div className="attendance-save">
                <div>
                  <strong>{isRange
                    ? `${unmarkedCount} unmarked date${unmarkedCount === 1 ? '' : 's'} in selected range`
                    : (selectedDateMarked ? `Editing saved attendance for ${data.date}` : `New attendance for ${data.date}`)}</strong>
                  <span className="muted">{isRange ? 'The statuses and hours above are applied to every selected date.' : 'Status, hours, and notes are saved against the selected date.'}</span>
                  {isRange && (
                    <label className="attendance-update-check">
                      <input type="checkbox" name="update_existing" checked={updateExisting} onChange={(event) => setUpdateExisting(event.target.checked)} />
                      Update dates that are already marked
                    </label>
                  )}
                  {counts.UNMARKED > 0 && (
                    <span className="attendance-warning">Mark all {plural(counts.UNMARKED, 'staff member')} before saving. Use “Mark visible present” or select staff first.</span>
                  )}
                  {rangeFullyMarked && (
                    <span className="attendance-warning">All dates in this range are already marked. Tick “Update dates that are already marked” to save corrections.</span>
                  )}
                </div>
                <div className="attendance-save-actions">
                  <button type="button" className="secondary-button" onClick={resetChanges}>Reset changes</button>
                  <button type="submit" className="primary-button" disabled={!canSave}>{saveLabel}</button>
                </div>
              </div>
            </form>
          </div>
        )}
      </section>
      {editingCell && (
        <AttendanceCellEditor
          cell={editingCell}
          onClose={() => setEditingCell(null)}
          onSave={saveCell}
        />
      )}
    </section>
  );
}

function AddStaffPage({ onSubmit }) {
  return <section className="page-content"><PortalHeader title="Register staff member" description="Add a staff record for attendance and HR reporting" actions={<a href="/hr/attendance" className="secondary-button">Back to attendance</a>}/><section className="section-card"><form action="/hr/staff/add" method="post" onSubmit={onSubmit} className="portal-form"><FormField label="Full name" name="name" maxLength="120" required/><FormField label="Department" name="department" maxLength="120" required/><button className="primary-button">Add employee</button></form></section></section>;
}

function HrReportPage({ data, navigate }) {
  const params = new URLSearchParams(window.location.search);
  if (!data) return <div className="loading">Loading HR report…</div>;
  return <section className="page-content"><PortalHeader title="Attendance and payroll report" description="Filter by date and department; export detailed attendance summaries" actions={<button className="secondary-button" onClick={()=>navigate('/hr/attendance')}>Daily attendance</button>}/><section className="section-card"><form method="get" action="/hr/report" className="portal-form"><FormField label="Start date" name="start_date" type="date" defaultValue={data.start_date} required/><FormField label="End date" name="end_date" type="date" defaultValue={data.end_date} required/><label>Department<select name="department" defaultValue={data.department}><option value="ALL">All departments</option>{data.departments.map((dept)=><option key={dept}>{dept}</option>)}</select></label><button className="primary-button">Generate report</button></form>{data.start_date&&data.end_date&&<><div className="section-title"><h2>Attendance {data.start_date} to {data.end_date}</h2><div className="row-actions"><a className="secondary-button" href={`/hr/export/csv?${params}`}>Download CSV</a><a className="secondary-button" href={`/hr/export/excel?${params}`}>Download Excel</a></div></div><DataTable headers={['Staff','Department','Days worked','Off days','Holidays','Hours','Overtime','Undertime']}>{data.rows.map((row)=><tr key={row.staff.id}><td><button className="text-button" onClick={()=>navigate(`/hr/staff/${row.staff.id}`)}>{row.staff.name}</button></td><td>{row.staff.department}</td><td>{row.days_worked}</td><td>{row.off_day_work}</td><td>{row.holiday_work}</td><td>{Number(row.total_hours).toFixed(2)}</td><td>{Number(row.overtime_hours).toFixed(2)}</td><td>{Number(row.undertime_hours).toFixed(2)}</td></tr>)}</DataTable></>}</section></section>;
}

function StaffLedgerPage({ data, navigate }) {
  if (!data) return <div className="loading">Loading staff ledger…</div>;
  const query = new URLSearchParams(window.location.search);
  return <section className="page-content"><PortalHeader title={data.staff.name} description={`${data.staff.department} · ${data.staff.id}`} actions={<button className="secondary-button" onClick={()=>navigate('/hr/attendance')}>Back to attendance</button>}/><section className="section-card"><form method="get" className="portal-form"><FormField label="From date" name="start_date" type="date" defaultValue={data.start_date}/><FormField label="To date" name="end_date" type="date" defaultValue={data.end_date}/><button className="primary-button">Filter ledger</button><a className="secondary-button" href={`/hr/staff/${data.staff.id}/export/csv?${query}`}>CSV</a><a className="secondary-button" href={`/hr/staff/${data.staff.id}/export/xls?${query}`}>Excel</a></form><div className="metric-grid"><Metric icon={Activity} color="blue" label="Days worked" value={data.summary.total_days} detail="In selected period" onClick={() => navigate('/hr/report')}/><Metric icon={ClipboardList} color="green" label="Total hours" value={Number(data.summary.total_hours).toFixed(2)} detail="Recorded attendance" onClick={() => navigate('/hr/report')}/><Metric icon={Activity} color="amber" label="Off-day shifts" value={data.summary.off_day_shifts} detail="Flagged workdays" onClick={() => navigate('/hr/report')}/><Metric icon={Activity} color="violet" label="Holiday shifts" value={data.summary.holiday_shifts} detail="Flagged holidays" onClick={() => navigate('/hr/report')}/></div><DataTable headers={['Date','Status','Hours','Off-day','Holiday','Notes']}>{data.history.map((entry)=><tr key={entry.date}><td>{entry.date}</td><td><Status value={entry.status}/></td><td>{entry.hours_worked}</td><td>{entry.is_off_day_work?'Yes':'—'}</td><td>{entry.is_holiday_work?'Yes':'—'}</td><td>{entry.notes||'—'}</td></tr>)}</DataTable></section></section>;
}

function ProcurementPage({ data, navigate }) {
  const [search, setSearch] = useState('');
  const [tab, setTab] = useState('overview');
  if (!data) return <div className="loading">Loading procurement analytics…</div>;
  const records = (data.records || []).filter((row) => `${row.id} ${row.item} ${row.audit_ref} ${row.invoice_ref}`.toLowerCase().includes(search.toLowerCase()));
  const ap = data.ap_aging || { buckets: {}, total: '0', overdue_total: '0', rows: [] };
  const spendTable = (title, index, description, rows) => <section className="section-card">
    <div className="section-title"><div><span className="section-index">{index}</span><div><h2>{title}</h2><p>{description}</p></div></div></div>
    <DataTable headers={['Name', 'Recorded spend']}>
      {(rows || []).length ? rows.map((row) => <tr key={row.name}><td>{row.name}</td><td>{currency.format(Number(row.amount))}</td></tr>) : <EmptyRow columns={2} text="No payment history yet." />}
    </DataTable>
  </section>;
  return <section className="page-content procurement-content">
    <PortalHeader title="Procurement analytics" description="Orders, goods received, spend, variances, and payables" actions={<button className="secondary-button" onClick={() => navigate('/expenses')}>Back to procurement</button>} />
    <div className="page-tabs" role="tablist" aria-label="Procurement analytics views">
      {[['overview', 'Overview'], ['spend', 'Spend'], ['variances', 'Variances'], ['payables', 'Payables aging']].map(([id, label]) => <button key={id} type="button" role="tab" aria-selected={tab === id} className={tab === id ? 'page-tab-current' : ''} onClick={() => setTab(id)}>{label}</button>)}
    </div>
    {tab === 'overview' && <>
    <div className="metric-grid procurement-summary">
      <Metric icon={CircleDollarSign} color="blue" label="Committed LPO spend" unit="KSh" value={amount.format(Number(data.committed))} detail="Approved purchase orders" onClick={() => navigate('/expenses')} />
      <Metric icon={PackageCheck} color="green" label="Goods received" unit="KSh" value={amount.format(Number(data.received_value_total || 0))} detail="Accepted GRN value" onClick={() => navigate('/expenses')} />
      <Metric icon={Activity} color="amber" label="Price variance" unit="KSh" value={amount.format(Number(data.price_variance_total || 0))} detail="Received cost vs ordered cost" onClick={() => navigate('/expenses')} />
      <Metric icon={ClipboardList} color="red" label="Outstanding receipt" unit="KSh" value={amount.format(Number(data.outstanding_receipt_value || 0))} detail="Ordered but not yet received" onClick={() => navigate('/expenses')} />
    </div>
    <div className="metric-grid procurement-status">{Object.entries(data.status_counts).map(([label, count]) => <Metric key={label} icon={ClipboardList} color="violet" label={label} value={count} detail="Documents" />)}</div>
    {tab === 'spend' && <>
      {spendTable('Spend by supplier', '01', 'Payments grouped by supplier master record', data.spend_by_supplier)}
      {spendTable('Spend by department / cost centre', '02', 'Payments grouped by the department recorded on the purchase document', data.spend_by_department)}
      {spendTable('Spend by procurement category', '03', 'Payments allocated across purchase lines by ordered value', data.spend_by_category)}
      {spendTable('Spend by buyer / caretaker', '06', 'Recorded payments grouped by the buyer responsible for the purchase', data.cost_centers)}
    </>}
    <section className="section-card">
      <div className="section-title"><div><span className="section-index">04</span><div><h2>Receipt and match status</h2><p>Three-way control across ordered, received, and paid values</p></div></div></div>
      <DataTable headers={['Bucket', 'Documents']}>
        {Object.entries(data.receipt_status_counts || {}).map(([label, count]) => <tr key={`receipt-${label}`}><td>Receipt: {label}</td><td>{count}</td></tr>)}
        {Object.entries(data.match_status_counts || {}).map(([label, count]) => <tr key={`match-${label}`}><td>Match: {label}</td><td>{count}</td></tr>)}
      </DataTable>
    </section>
    </>}
    {tab === 'variances' && <>
    <section className="section-card">
      <div className="section-title"><div><h2>Receipt price variance</h2><p>Lines received at a different cost from the approved LPO</p></div></div>
      <DataTable headers={['Document', 'Date', 'Supplier', 'Price variance']}>
        {(data.price_variance_records || []).length ? data.price_variance_records.map((record) => <tr key={record.id}><td>{record.id}</td><td>{record.date}</td><td>{record.supplier}</td><td>{currency.format(Number(record.amount))}</td></tr>) : <EmptyRow columns={4} text="No receipt price variance recorded." />}
      </DataTable>
    </section>
    <section className="section-card">
      <div className="section-title"><div><h2>Variance audit log</h2><p>Search estimates and their recorded payment differences</p></div><label className="table-search"><Search size={16} /><input value={search} onChange={(event) => setSearch(event.target.value)} placeholder="Search reference or description" /></label></div>
      <DataTable headers={['ID / date', 'Description', 'Audit / invoice ref', 'Variance type', 'Amount']}>
        {records.length ? records.map((record) => <tr key={record.id}><td>{record.id}<small>{record.date}</small></td><td>{record.item}</td><td>{record.audit_ref || '—'} / {record.invoice_ref}</td><td>{record.variance_type}</td><td>{currency.format(Number(record.variance_amount))}</td></tr>) : <EmptyRow columns={5} text="No payment variance records." />}
      </DataTable>
    </section>
    </>}
    {tab === 'payables' && <section className="section-card">
      <div className="section-title"><div><h2>Accounts payable aging</h2><p>Unpaid approved purchase documents by due date</p></div><a className="secondary-button" href="/export_ap_aging_csv">Export AP aging</a></div>
      <div className="metric-grid ap-metrics">
        <Metric icon={CircleDollarSign} color="red" label="Total payable" unit="KSh" value={amount.format(Number(ap.total || 0))} detail={plural((ap.rows || []).length, 'open document')} />
        <Metric icon={Activity} color="amber" label="Overdue" unit="KSh" value={amount.format(Number(ap.overdue_total || 0))} detail="Past due date" />
        <Metric icon={CircleDollarSign} color="blue" label="Current" unit="KSh" value={amount.format(Number(ap.buckets?.current || 0))} detail="Not yet due" />
        <Metric icon={CircleDollarSign} color="violet" label="Over 90 days" unit="KSh" value={amount.format(Number(ap.buckets?.over_90 || 0))} detail="Oldest outstanding" />
      </div>
      <DataTable headers={['Document', 'Supplier', 'Invoice / due date', 'Days overdue', 'Balance', 'Bucket']}>
        {(ap.rows || []).length ? ap.rows.map((row) => <tr key={row.id}><td>{row.id}<small>{row.doc_type}</small></td><td>{row.supplier}<small>{row.department}</small></td><td>{row.invoice_ref}<small>{row.invoice_date || '—'} / {row.due_date || '—'}</small></td><td>{row.days_overdue}</td><td>{currency.format(Number(row.balance))}</td><td>{({ current: 'Current', '1_30': '1–30', '31_60': '31–60', '61_90': '61–90', over_90: '90+' }[row.bucket] || row.bucket)}</td></tr>) : <EmptyRow columns={6} text="No open accounts payable." />}
      </DataTable>
    </section>}
  </section>;
}

function SalesAnalyticsPage({ data, role, onSubmit }) {
  const [billCategory, setBillCategory] = useState('');
  const [billQuery, setBillQuery] = useState('');
  const [billPage, setBillPage] = useState(1);
  if (!data) return <div className="loading">Loading sales analytics…</div>;
  const params = new URLSearchParams(window.location.search);
  const selectedCategory = billCategory ? data.categories?.[billCategory] : null;
  const selectedBills = selectedCategory ? Array.from(
    new Map((selectedCategory.transactions || []).map((transaction) => [transaction.id, transaction])).values()
  ) : [];
  const filteredBills = selectedBills.filter((transaction) =>
    `${transaction.id} ${transaction.customer_name} ${transaction.reference} ${transaction.payment_method}`.toLowerCase().includes(billQuery.toLowerCase())
  );
  const billPages = Math.max(1, Math.ceil(filteredBills.length / 20));
  const visibleBills = filteredBills.slice((billPage - 1) * 20, billPage * 20);
  return <section className="page-content">
    <PortalHeader title="Sales and service analytics" description="Daily collections, payment methods, and paid versus pending bills"  />
    <section className="section-card">
      <form method="get" className="portal-form sales-filters">
        <FormField label="Business date" name="date" type="date" defaultValue={data.date} />
        <label>Service category<select name="service_search" defaultValue={params.get('service_search') || ''}><option value="">All categories</option>{(data.services || []).map((service) => <option key={service}>{service}</option>)}</select></label>
        <button className="primary-button">Apply filters</button>
      </form>
      <div className="metric-grid sales-metrics">
        <Metric icon={CircleDollarSign} color="green" label="Total collected" unit="KSh" value={amount.format(Number(data.total_revenue))} detail={`${plural(data.total_bill_count, 'bill', 'bills')}, ${data.paid_bill_count} paid`} onClick={() => navigate('/analytics')} />
        <Metric icon={CircleDollarSign} color="blue" label="M-Pesa collected" unit="KSh" value={amount.format(Number(data.mpesa_revenue))} detail="Paid bills only" onClick={() => navigate('/analytics')} />
        <Metric icon={CircleDollarSign} color="amber" label="Cash collected" unit="KSh" value={amount.format(Number(data.cash_revenue))} detail="Paid bills only" onClick={() => navigate('/analytics')} />
        <Metric icon={ClipboardList} color="red" label="Pending bills" value={data.pending_bill_count} detail={currency.format(Number(data.pending_bill_total))} onClick={() => navigate('/analytics')} />
      </div>
      <DataTable headers={['Category', { label: 'Bills', num: true }, { label: 'Pax / qty', num: true }, { label: 'Paid', num: true }, { label: 'Pending', num: true }, { label: 'Collected', num: true }, 'Actions']}>
        {Object.entries(data.categories || {}).map(([category, summary]) => <tr key={category}>
          <td><strong>{category}</strong></td>
          <td className="num">{summary.count}</td>
          <td className="num">{summary.quantity}</td>
          <td className="num">{summary.paid_count}</td>
          <td className="num">{summary.pending_count}{summary.pending_count > 0 && <small>{currency.format(Number(summary.pending_total))} due</small>}</td>
          <td className="num"><strong>{currency.format(Number(summary.revenue))}</strong><small>M-Pesa {currency.format(Number(summary.mpesa_revenue))}, cash {currency.format(Number(summary.cash_revenue))}</small></td>
          <td>{summary.count ? <button type="button" className="text-button" onClick={() => { setBillCategory(category); setBillQuery(''); setBillPage(1); }}>View bills</button> : <span className="muted">—</span>}</td>
        </tr>)}
      </DataTable>
    </section>

    {selectedCategory && <Modal wide title={`${billCategory} bills`} onClose={() => setBillCategory('')}>
      <div className="bill-detail">
        <div className="bill-detail-bar">
          <label className="catalog-search"><Search size={16} /><input value={billQuery} onChange={(event) => { setBillQuery(event.target.value); setBillPage(1); }} placeholder="Search bill, guest, or reference" /></label>
          <span className="muted">{plural(filteredBills.length, 'bill')}</span>
        </div>
        <div className="bill-detail-metrics">
          <span><small>Bills</small><strong>{selectedCategory.count}</strong></span>
          <span><small>Paid</small><strong>{selectedCategory.paid_count}</strong></span>
          <span><small>Pending</small><strong>{currency.format(Number(selectedCategory.pending_total))}</strong></span>
          <span><small>Collected</small><strong>{currency.format(Number(selectedCategory.revenue))}</strong></span>
        </div>
        <div className="table-wrap">
          <table><thead><tr><th>Bill</th><th>Guest</th><th>Status</th><th>Amount</th><th>Payment</th><th>Reference</th></tr></thead><tbody>
            {visibleBills.length ? visibleBills.map((transaction) => <tr key={transaction.id}><td className="mono"><a className="text-button" href={`/invoice/${transaction.id}`}>{transaction.id}</a><small>{transaction.date}</small></td><td>{transaction.customer_name}</td><td><Status value={transaction.status} /></td><td>{currency.format(Number(transaction.amount))}</td><td>{transaction.payment_method}</td><td className="mono">{transaction.reference}</td></tr>) : <EmptyRow columns={6} text="No bills match this search." />}
          </tbody></table>
        </div>
        <div className="bill-detail-pagination"><button type="button" className="secondary-button" disabled={billPage <= 1} onClick={() => setBillPage((page) => page - 1)}>Previous</button><span className="muted">Page {billPage} of {billPages}</span><button type="button" className="secondary-button" disabled={billPage >= billPages} onClick={() => setBillPage((page) => page + 1)}>Next</button></div>
      </div>
    </Modal>}
  </section>;
}

function ShiftReportPage({ data, navigate }) {
  if (!data) return <div className="loading">Loading shift report…</div>;
  return <section className="page-content">
    <PortalHeader title="Shift collection report" description={`Paid transactions for ${data.date}`} actions={<button className="secondary-button" onClick={() => window.print()}><Printer size={15} /> Print</button>} />
    <section className="section-card">
      <form method="get" className="portal-form"><FormField label="Business date" name="date" type="date" defaultValue={data.date} /><button className="primary-button">Load report</button></form>
      <div className="metric-grid">
        <Metric icon={CircleDollarSign} color="green" label="Total collected" unit="KSh" value={amount.format(Number(data.total_revenue))} detail="Paid bills only" onClick={() => navigate('/shift_report')} />
        <Metric icon={ClipboardList} color="blue" label="Paid bills" value={data.total_transactions} detail="Included in this report" onClick={() => navigate('/shift_report')} />
      </div>
      <DataTable headers={['Bill ID', 'Date / time', 'Customer', 'Service', 'Guests', 'Amount', 'Payment method', 'Reference']}>
        {(data.transactions || []).map((transaction) => <tr key={transaction.id}><td>{transaction.id}</td><td>{transaction.date}</td><td>{transaction.customer_name}</td><td>{transaction.service_summary || transaction.category}</td><td>{transaction.pax}</td><td>{currency.format(Number(transaction.amount))}</td><td>{transaction.payment_method}</td><td>{transaction.reference}</td></tr>)}
      </DataTable>
      <div className="section-title"><strong>Total: {currency.format(Number(data.total_revenue))}</strong><a className="secondary-button" href={`/export_csv?date=${data.date}`}>Export transactions</a></div>
    </section>
  </section>;
}

function RecoveryReceivablesPage({ data, role, navigate, onSubmit }) {
  const [settleId, setSettleId] = useState('');
  const [writeOffId, setWriteOffId] = useState('');
  const [recoveryFilter, setRecoveryFilter] = useState('ALL');
  const [recoveryQuery, setRecoveryQuery] = useState('');
  const [recoveryPage, setRecoveryPage] = useState(1);
  if (!data) return <div className="loading">Loading recovery receivables…</div>;

  const now = new Date();
  const todayIso = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-${String(now.getDate()).padStart(2, '0')}`;
  const receivables = data.receivables || [];
  const recoveryCounts = {
    ALL: receivables.length,
    OPEN: receivables.filter((receivable) => ['OPEN', 'PARTIALLY_SETTLED'].includes(receivable.status)).length,
    SETTLED: receivables.filter((receivable) => receivable.status === 'SETTLED').length,
    WRITTEN_OFF: receivables.filter((receivable) => receivable.status === 'WRITTEN_OFF').length
  };
  const filteredReceivables = receivables.filter((receivable) => {
    const statusMatch = recoveryFilter === 'ALL'
      || (recoveryFilter === 'OPEN' && ['OPEN', 'PARTIALLY_SETTLED'].includes(receivable.status))
      || receivable.status === recoveryFilter;
    const searchMatch = `${receivable.reference} ${receivable.borrower} ${receivable.department || ''} ${receivable.description}`.toLowerCase().includes(recoveryQuery.toLowerCase());
    return statusMatch && searchMatch;
  });
  const recoveryPageCount = Math.max(1, Math.ceil(filteredReceivables.length / 10));
  const visibleReceivables = filteredReceivables.slice((recoveryPage - 1) * 10, recoveryPage * 10);
  const methods = data.methods || ['CASH'];
  const settleReceivable = receivables.find((row) => row.id === settleId);
  const writeOffReceivable = receivables.find((row) => row.id === writeOffId);
  const activeStatuses = ['OPEN', 'PARTIALLY_SETTLED'];
  const aging = data.aging || {};

  return <section className="page-content">
    <PortalHeader title="Recovery receivables" description="Damage and loss charges, settlements, write-offs, and overdue aging" actions={<a className="secondary-button" href="/export_recovery_receivables_csv">Export receivables</a>} />
    <div className="metric-grid">
      <Metric icon={CircleDollarSign} color="red" label="Outstanding" unit="KSh" value={amount.format(Number(data.summary?.outstanding ?? 0))} detail={plural(data.summary?.open_count ?? 0, 'open receivable')} onClick={() => navigate('/recovery_receivables')} />
      <Metric icon={Activity} color="amber" label="Overdue" unit="KSh" value={amount.format(Number(data.summary?.overdue_amount ?? 0))} detail={`${data.summary?.overdue_count ?? 0} past due date`} onClick={() => navigate('/recovery_receivables')} />
      <Metric icon={PackageCheck} color="green" label="Settled" unit="KSh" value={amount.format(Number(data.summary?.total_settled ?? 0))} detail={`${data.summary?.settled_count ?? 0} closed by settlement`} onClick={() => navigate('/recovery_receivables')} />
      <Metric icon={ChartColumn} color="violet" label="Written off" unit="KSh" value={amount.format(Number(data.summary?.written_off_amount ?? 0))} detail={`${data.summary?.written_off_count ?? 0} written off`} onClick={() => navigate('/recovery_receivables')} />
    </div>

    <div className="aging-strip" aria-label="Recovery aging summary">
      {[['Current', aging.current], ['1–30 days', aging['1_30']], ['31–60 days', aging['31_60']], ['61–90 days', aging['61_90']], ['Over 90 days', aging.over_90]].map(([label, value]) => <span key={label}><small>{label}</small><strong>{currency.format(Number(value || 0))}</strong></span>)}
    </div>

    <section className="section-card">
      <div className="section-title"><div><span className="section-index">02</span><div><h2>Recovery register</h2><p>{filteredReceivables.length} of {plural(receivables.length, 'receivable')}</p></div></div></div>
      <div className="recovery-toolbar"><div className="tabs">{[['ALL', 'All'], ['OPEN', 'Open'], ['SETTLED', 'Settled'], ['WRITTEN_OFF', 'Written off']].map(([id, label]) => <button key={id} type="button" className={recoveryFilter === id ? 'tab-current' : ''} onClick={() => { setRecoveryFilter(id); setRecoveryPage(1); }}>{label} <span>{recoveryCounts[id]}</span></button>)}</div><label className="table-search"><Search size={16}/><input value={recoveryQuery} onChange={(event) => { setRecoveryQuery(event.target.value); setRecoveryPage(1); }} placeholder="Search reference or borrower" /></label></div>
      <DataTable headers={['Reference', 'Borrower', 'Description', 'Due', 'Status', { label: 'Balance', num: true }, 'Actions']} empty="No recovery receivables match this filter.">
        {visibleReceivables.map((receivable) => <tr key={receivable.id}>
          <td><strong className="mono">{receivable.reference}</strong><small>Issued {formatDate(receivable.issue_date)}</small></td>
          <td>{receivable.borrower}<small>{receivable.department || 'Unassigned department'}</small></td>
          <td className="recovery-desc" title={receivable.description}>{receivable.description}</td>
          <td>{formatDate(receivable.due_date)}{receivable.is_overdue && <small className="danger-text">{plural(receivable.days_overdue, 'day')} overdue</small>}</td>
          <td><Status value={receivable.status} /></td>
          <td className="num"><strong>{currency.format(Number(receivable.balance))}</strong><small>of {currency.format(Number(receivable.amount))}</small></td>
          <td><RowActionMenu title={receivable.reference}>
            <p className="popup-note">{receivable.description}</p>
            {receivable.transfer_id && <p className="popup-note">Transfer {receivable.transfer_id}{receivable.asset_tracking_id ? `, asset record #${receivable.asset_tracking_id}` : ''}</p>}
            {receivable.settlements?.length > 0 && <div className="popup-detail">{receivable.settlements.map((settlement) => <p key={`${settlement.settled_on}-${settlement.amount}`}>{formatDate(settlement.settled_on)} · {currency.format(Number(settlement.amount))} · {settlement.method}</p>)}</div>}
            {receivable.write_off_reason && <p className="popup-note">{receivable.write_off_reason}</p>}
            {activeStatuses.includes(receivable.status) && role === 'admin' ? <><button type="button" className="menu-item success-text" onClick={() => setSettleId(receivable.id)}>Settle receivable</button><button type="button" className="menu-item danger-text" onClick={() => setWriteOffId(receivable.id)}>Write off</button></> : <p className="muted">This receivable is closed.</p>}
          </RowActionMenu></td>
        </tr>)}
      </DataTable>
      <div className="recovery-pagination"><span className="muted">Showing {filteredReceivables.length ? (recoveryPage - 1) * 10 + 1 : 0}–{Math.min(recoveryPage * 10, filteredReceivables.length)} of {filteredReceivables.length}</span><div className="row-actions"><button type="button" className="secondary-button" disabled={recoveryPage <= 1} onClick={() => setRecoveryPage((page) => page - 1)}>Previous</button><span className="muted">Page {recoveryPage} of {recoveryPageCount}</span><button type="button" className="secondary-button" disabled={recoveryPage >= recoveryPageCount} onClick={() => setRecoveryPage((page) => page + 1)}>Next</button></div></div>
    </section>

    {settleReceivable && <Modal title={`Settle ${settleReceivable.reference}`} onClose={() => setSettleId('')}>
      <form action={`/recovery_receivables/${settleReceivable.id}/settle`} method="post" onSubmit={(event) => { onSubmit(event).then((saved) => { if (saved) setSettleId(''); }); }} className="form-grid">
        <FormSection title="Settlement" description="Amount received, date, and payment reference">
          <FormField label="Settlement amount (KSh)" name="amount" type="number" min="0.01" step="0.01" max={settleReceivable.balance} defaultValue={settleReceivable.balance} required />
          <FormField label="Settlement date" name="settled_on" type="date" defaultValue={todayIso} required />
          <label>Method<select name="method" defaultValue="CASH">{methods.map((method) => <option key={method}>{method}</option>)}</select></label>
          <FormField label="Reference or receipt" name="reference" maxLength="100" />
          <label className="full">Notes<input name="notes" maxLength="500" placeholder="Optional settlement note" /></label>
        </FormSection>
        <ModalActions onCancel={() => setSettleId('')} submitLabel="Record settlement" />
      </form>
    </Modal>}

    {writeOffReceivable && <Modal title={`Write off ${writeOffReceivable.reference}`} onClose={() => setWriteOffId('')}>
      <form action={`/recovery_receivables/${writeOffReceivable.id}/write_off`} method="post" onSubmit={(event) => { onSubmit(event).then((saved) => { if (saved) setWriteOffId(''); }); }} className="form-grid">
        <FormSection title="Write-off" description={`This removes ${currency.format(Number(writeOffReceivable.balance))} from active receivables. The record and reason are kept for audit.`}>
          <label className="full">Reason<input name="reason" maxLength="500" required placeholder="Why this balance will not be recovered" /></label>
        </FormSection>
        <ModalActions onCancel={() => setWriteOffId('')} submitLabel="Write off receivable" destructive />
      </form>
    </Modal>}
  </section>;
}

function FixedAssetsPage({ data, role, navigate, onSubmit }) {
  const [disposeAssetId, setDisposeAssetId] = useState('');
  const [editAssetId, setEditAssetId] = useState('');
  const [addAssetOpen, setAddAssetOpen] = useState(false);
  const [depreciateOpen, setDepreciateOpen] = useState(false);
  if (!data) return <div className="loading">Loading fixed-asset register…</div>;

  const now = new Date();
  const todayIso = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-${String(now.getDate()).padStart(2, '0')}`;
  const assets = data.assets || [];
  const categories = data.categories || [];
  const suppliers = data.suppliers || [];
  const departments = data.departments || [];
  const inventoryItems = data.inventory_items || [];
  const activeSuppliers = suppliers.filter((supplier) => supplier.is_active);
  const editAsset = assets.find((asset) => asset.id === editAssetId);
  const disposeAsset = assets.find((asset) => asset.id === disposeAssetId);
  const activeStatuses = ['IN_USE', 'IN_STORE', 'UNDER_REPAIR'];

  const fillAsset = (event) => {
    const item = inventoryItems.find((entry) => String(entry.id) === event.currentTarget.value);
    if (!item) return;
    const form = event.currentTarget.closest('form');
    if (!form) return;
    const name = form.querySelector('input[name="name"]');
    const subcategory = form.querySelector('input[name="subcategory"]');
    const category = form.querySelector('select[name="category"]');
    const cost = form.querySelector('input[name="acquisition_cost"]');
    if (name && !name.value) name.value = item.name;
    if (subcategory && !subcategory.value) subcategory.value = item.subcategory || '';
    if (category && item.category) category.value = item.category;
    if (cost && !cost.value && item.unit_cost) cost.value = item.unit_cost;
  };

  return <section className="page-content fixed-assets-content">
    <PortalHeader title="Fixed assets" description="Register, depreciation, net book value, and custody" actions={<>{role === 'admin' && <button className="secondary-button" onClick={() => setDepreciateOpen(true)}><Clock size={15} /> Run depreciation</button>}<ActionMenu label="Export"><a className="menu-item" href="/export_fixed_assets_csv">Asset register CSV</a><a className="menu-item" href="/export_depreciation_csv">Depreciation CSV</a></ActionMenu>{role === 'admin' && <button className="primary-button" onClick={() => setAddAssetOpen(true)}><Plus size={16} /> Add asset</button>}</>} />
    <div className="metric-grid">
      <Metric icon={BriefcaseBusiness} color="blue" label="Active assets" value={data.summary?.active_count ?? 0} detail={`${data.summary?.disposed_count ?? 0} disposed / written off`} onClick={() => navigate('/fixed_assets')} />
      <Metric icon={CircleDollarSign} color="green" label="Acquisition cost" unit="KSh" value={amount.format(Number(data.summary?.total_cost ?? 0))} detail="Active register only" onClick={() => navigate('/fixed_assets')} />
      <Metric icon={Activity} color="amber" label="Accumulated depreciation" unit="KSh" value={amount.format(Number(data.summary?.total_accumulated ?? 0))} detail={`${currency.format(Number(data.summary?.monthly_depreciation ?? 0))} monthly charge`} onClick={() => navigate('/fixed_assets')} />
      <Metric icon={PackageCheck} color="violet" label="Net book value" unit="KSh" value={amount.format(Number(data.summary?.total_nbv ?? 0))} detail={`${data.summary?.entry_count ?? 0} posted entries`} onClick={() => navigate('/fixed_assets')} />
    </div>

    <section className="section-card">
      <div className="section-title"><div><span className="section-index">02</span><div><h2>Asset register</h2><p>{plural(assets.length, 'asset')} in the accounting register</p></div></div></div>
      <DataTable headers={['Asset', 'Category / status', 'Acquisition', 'Cost / NBV', 'Depreciation', 'Location / custodian', 'Actions']}>
        {assets.length ? assets.map((asset) => <tr key={asset.id}>
          <td><strong>{asset.name}</strong><small>{asset.asset_tag} · {asset.serial_number || '—'}</small></td>
          <td>{asset.category}<small>{asset.subcategory || '—'} · {asset.department || 'Unassigned department'}</small><Status value={asset.status} />{!asset.is_capitalized && <small className="rejection-note">Returned to store</small>}{asset.is_capitalized && <small>{asset.asset_tracking_id ? `Capitalised from issue #${asset.asset_tracking_id}` : 'Capitalised manually'}</small>}</td>
          <td>{formatDate(asset.acquisition_date)}<small>Qty {asset.quantity}</small></td>
          <td>Cost: {currency.format(Number(asset.acquisition_cost))}<br/><strong>NBV: {currency.format(Number(asset.net_book_value))}</strong></td>
          <td>Accum: {currency.format(Number(asset.accumulated_depreciation))}<br/><small>{currency.format(Number(asset.monthly_depreciation))}/month · {asset.useful_life_months} months</small></td>
          <td>{asset.location || '—'}<small>{asset.custodian || '—'}{asset.supplier && ` · ${asset.supplier}`}</small></td>
          <td>{['DISPOSED', 'LOST'].includes(asset.status) ? <small>{asset.status === 'DISPOSED' ? 'Disposed' : 'Written off'} {formatDate(asset.disposal_date)} · {currency.format(Number(asset.gain_loss_on_disposal || 0))} gain/loss</small> : role === 'admin' ? <RowActionMenu title="Asset actions"><button type="button" className="menu-item" onClick={() => setEditAssetId(asset.id)}>Edit asset</button><button type="button" className="menu-item danger-text" onClick={() => setDisposeAssetId(asset.id)}>Dispose asset</button></RowActionMenu> : <span className="muted">—</span>}</td>
        </tr>) : <EmptyRow columns={7} text="No fixed assets recorded yet." />}
      </DataTable>
    </section>

    <section className="section-card">
      <div className="section-title"><div><span className="section-index">03</span><div><h2>Depreciation history</h2><p>Most recent posted entries</p></div></div></div>
      <DataTable headers={['Period', 'Asset', 'Amount', 'Accumulated after', 'Posted']}>
        {(data.depreciation_entries || []).length ? data.depreciation_entries.map((entry) => <tr key={entry.id}><td>{entry.period}</td><td>{entry.asset_tag} · {entry.asset_name}</td><td>{currency.format(Number(entry.amount))}</td><td>{currency.format(Number(entry.accumulated_after))}</td><td>{formatDate(entry.created_at)}<small>{entry.created_by || '—'}</small></td></tr>) : <EmptyRow columns={5} text="No depreciation posted yet." />}
      </DataTable>
    </section>

    {depreciateOpen && <Modal title="Run depreciation" description="Posts missing monthly straight-line entries through the selected period. Each asset and period can be posted only once." onClose={() => setDepreciateOpen(false)}>
      <form action="/fixed_assets/depreciate" method="post" onSubmit={(event) => { onSubmit(event).then((saved) => { if (saved) setDepreciateOpen(false); }); }} className="form-grid">
        <FormField label="Depreciation through period" name="period" type="month" defaultValue={data.summary?.current_period} required />
        <ModalActions onCancel={() => setDepreciateOpen(false)} submitLabel="Post depreciation" />
      </form>
    </Modal>}

    {addAssetOpen && <Modal wide title="Add fixed asset" onClose={() => setAddAssetOpen(false)}>
      <form action="/fixed_assets/add" method="post" onSubmit={(event) => { onSubmit(event).then((saved) => { if (saved) setAddAssetOpen(false); }); }} className="form-grid">
        <FormSection title="Asset details" description="Asset details and location">
          <FormField label="Asset name" name="name" maxLength="150" required />
          <label>Category<select name="category" defaultValue={categories[0] || 'Other'}>{categories.map((category) => <option key={category}>{category}</option>)}</select></label>
          <FormField label="Serial number" name="serial_number" maxLength="120" />
          <FormField label="Location" name="location" maxLength="120" />
          <FormField label="Custodian" name="custodian" maxLength="120" />
          <label>Department<select name="department_id" defaultValue=""><option value="">Unassigned department</option>{departments.map((department) => <option key={department.id} value={department.id}>{department.name}</option>)}</select></label>
        </FormSection>
        <FormSection title="Acquisition" description="When the club bought it and what it cost">
          <FormField label="Acquisition date" name="acquisition_date" type="date" defaultValue={todayIso} required />
          <FormField label="Total acquisition cost (KSh)" name="acquisition_cost" type="number" min="0.01" step="0.01" required />
        </FormSection>
        <details className="form-advanced">
          <summary>More details</summary>
          <div className="form-section-grid">
            <label>Inventory item (optional)<select name="inventory_item_id" defaultValue="" onChange={fillAsset}><option value="">No linked store item</option>{inventoryItems.filter((item) => item.is_active).map((item) => <option key={item.id} value={item.id}>{item.name} · {item.category}</option>)}</select></label>
            <label>Supplier (optional)<select name="supplier_id" defaultValue=""><option value="">Unassigned supplier</option>{activeSuppliers.map((supplier) => <option key={supplier.id} value={supplier.id}>{supplier.name}</option>)}</select></label>
            <FormField label="Subcategory" name="subcategory" maxLength="60" />
            <FormField label="Quantity" name="quantity" type="number" min="0.001" step="0.001" defaultValue="1" />
            <FormField label="Salvage value (KSh)" name="salvage_value" type="number" min="0" step="0.01" defaultValue="0" />
            <FormField label="Useful life (months)" name="useful_life_months" type="number" min="1" max="600" placeholder="Category default" />
            <FormField label="Description" name="description" maxLength="500" />
          </div>
        </details>
        <ModalActions onCancel={() => setAddAssetOpen(false)} submitLabel="Add asset" />
      </form>
    </Modal>}

    {editAsset && <Modal wide title={`Edit ${editAsset.asset_tag}`} onClose={() => setEditAssetId('')}>
      <form action={`/fixed_assets/${editAsset.id}/update`} method="post" onSubmit={(event) => { onSubmit(event).then((saved) => { if (saved) setEditAssetId(''); }); }} className="form-grid">
        <FormSection title="Asset details" description="Asset details and location">
          <FormField label="Asset name" name="name" maxLength="150" defaultValue={editAsset.name} required />
          <label>Category<select name="category" defaultValue={editAsset.category}>{categories.map((category) => <option key={category}>{category}</option>)}</select></label>
          <FormField label="Serial number" name="serial_number" maxLength="120" defaultValue={editAsset.serial_number || ''} />
          <label>Status<select name="status" defaultValue={editAsset.status}><option value="IN_USE">In use</option><option value="IN_STORE">In store</option><option value="UNDER_REPAIR">Under repair</option></select></label>
          <FormField label="Location" name="location" maxLength="120" defaultValue={editAsset.location || ''} />
          <FormField label="Custodian" name="custodian" maxLength="120" defaultValue={editAsset.custodian || ''} />
          <label>Department<select name="department_id" defaultValue={editAsset.department_id || ''}><option value="">Unassigned department</option>{departments.map((department) => <option key={department.id} value={department.id}>{department.name}</option>)}</select></label>
        </FormSection>
        <details className="form-advanced">
          <summary>More details</summary>
          <div className="form-section-grid">
            <label>Supplier<select name="supplier_id" defaultValue={editAsset.supplier_id || ''}><option value="">Unassigned supplier</option>{suppliers.map((supplier) => <option key={supplier.id} value={supplier.id}>{supplier.name}</option>)}</select></label>
            <FormField label="Subcategory" name="subcategory" maxLength="60" defaultValue={editAsset.subcategory || ''} />
            <FormField label="Useful life (months)" name="useful_life_months" type="number" min="1" max="600" defaultValue={editAsset.useful_life_months} disabled={Number(editAsset.accumulated_depreciation) > 0} />
            <FormField label="Salvage value (KSh)" name="salvage_value" type="number" min="0" step="0.01" defaultValue={editAsset.salvage_value} disabled={Number(editAsset.accumulated_depreciation) > 0} />
            <FormField label="Description" name="description" maxLength="500" defaultValue={editAsset.description || ''} />
            {Number(editAsset.accumulated_depreciation) > 0 && <p className="full muted">Useful life and salvage are locked after depreciation has been posted.</p>}
          </div>
        </details>
        <ModalActions onCancel={() => setEditAssetId('')} submitLabel="Save changes" />
      </form>
    </Modal>}

    {disposeAsset && <Modal title={`Dispose ${disposeAsset.asset_tag}`} onClose={() => setDisposeAssetId('')}>
      <form action={`/fixed_assets/${disposeAsset.id}/dispose`} method="post" onSubmit={(event) => { onSubmit(event).then((saved) => { if (saved) setDisposeAssetId(''); }); }} className="form-grid">
        <FormSection title="Disposal" description="Record how the asset left the register">
          <label>Disposal type<select name="disposal_type" defaultValue="DISPOSED"><option value="DISPOSED">Sold or disposed</option><option value="LOST">Lost or written off</option></select></label>
          <FormField label="Disposal date" name="disposal_date" type="date" defaultValue={todayIso} required />
          <FormField label="Proceeds (KSh)" name="disposal_proceeds" type="number" min="0" step="0.01" defaultValue="0" />
          <label className="full">Reason<input name="disposal_reason" maxLength="500" required placeholder="Sale, write-off, loss, or disposal reason" /></label>
          <p className="full muted">Post depreciation through the month before disposal first. Disposal does not backfill missing depreciation.</p>
        </FormSection>
        <ModalActions onCancel={() => setDisposeAssetId('')} submitLabel="Dispose asset" />
      </form>
    </Modal>}
  </section>;
}

function InventoryLoading() {
  return <section className="page-content inventory-content" aria-busy="true" aria-label="Loading inventory">
    <header className="inventory-hero inventory-hero-loading">
      <div><div className="skeleton skeleton-title"></div><div className="skeleton skeleton-sub"></div></div>
      <div className="skeleton skeleton-button"></div>
    </header>
    <section className="inventory-ledger">
      {[0, 1, 2, 3, 4].map((index) => <div className="ledger-cell" key={index}><div className="skeleton skeleton-label"></div><div className="skeleton skeleton-value"></div><div className="skeleton skeleton-detail"></div></div>)}
    </section>
    <section className="section-card">
      <div className="section-title"><div className="skeleton skeleton-heading"></div></div>
      <div className="inventory-loading-block"></div>
    </section>
    <section className="section-card">
      <div className="section-title"><div className="skeleton skeleton-heading"></div></div>
      <div className="inventory-loading-rows">{[0, 1, 2].map((index) => <div className="skeleton skeleton-row" key={index}></div>)}</div>
    </section>
  </section>;
}

function InventoryPage({ data, role, user, onSubmit, view }) {
  const initialParams = new URLSearchParams(window.location.search);
  const initialView = initialParams.get('view') || view || '';
  const initialSection = initialParams.get('section') || (initialView === 'requests' || initialView === 'requisitions' ? 'requests' : initialView === 'assets' ? 'assets' : initialView === 'activity' ? 'activity' : 'stock');
  const initialTool = initialParams.get('tool') || (['reorder', 'counts', 'returns', 'locations', 'catalogue'].includes(initialView) ? initialView : 'catalogue');
  const [tab, setTab] = useState(initialParams.get('type') || 'all');
  const [stockView, setStockView] = useState(initialTool);
  const [section, setSection] = useState(initialSection);
  const [modal, setModal] = useState('');
  const [locationStock, setLocationStock] = useState([]);
  const [stockCounts, setStockCounts] = useState([]);
  const [supplierReturns, setSupplierReturns] = useState([]);
  const [countRows, setCountRows] = useState([0]);
  const [countRowSeq, setCountRowSeq] = useState(1);
  const [rejectCountId, setRejectCountId] = useState(null);
  const [returnSupplierItemId, setReturnSupplierItemId] = useState(null);
  const [returnAssetId, setReturnAssetId] = useState('');
  const [rejectRequestId, setRejectRequestId] = useState('');
  const [editItemId, setEditItemId] = useState('');
  const [moveItemId, setMoveItemId] = useState(null);
  const [moveSourceId, setMoveSourceId] = useState('');
  const [moveDestinationId, setMoveDestinationId] = useState('');
  const [editLocationId, setEditLocationId] = useState(null);
  const [actionItemId, setActionItemId] = useState(null);
  const [detailItemId, setDetailItemId] = useState(initialParams.get('item') ? Number(initialParams.get('item')) || initialParams.get('item') : null);
  const [receiveItemId, setReceiveItemId] = useState('');
  const [expandedCountId, setExpandedCountId] = useState(null);
  const [reorderSelectedIds, setReorderSelectedIds] = useState([]);
  const reorderInitialized = useRef(false);
  const [categoryFilter, setCategoryFilter] = useState(initialParams.get('category') || 'ALL');
  const [subcategoryFilter, setSubcategoryFilter] = useState(initialParams.get('subcategory') || 'ALL');
  const [locationFilter, setLocationFilter] = useState(initialParams.get('location') || 'ALL');
  const [supplierFilter, setSupplierFilter] = useState(initialParams.get('supplier') || 'ALL');
  const [departmentFilter, setDepartmentFilter] = useState(initialParams.get('department') || 'ALL');
  const [stockFilter, setStockFilter] = useState(initialParams.get('stock') || 'ALL');
  const [activeFilter, setActiveFilter] = useState(initialParams.get('active') || 'ALL');
  const [costFilter, setCostFilter] = useState(initialParams.get('cost') || 'ALL');
  const [sortBy, setSortBy] = useState(initialParams.get('sort') || 'name-asc');
  const [pageSize, setPageSize] = useState([12, 25, 50].includes(Number(initialParams.get('pageSize'))) ? Number(initialParams.get('pageSize')) : 12);
  const [requestQuery, setRequestQuery] = useState(initialParams.get('requestQuery') || '');
  const [requestStatus, setRequestStatus] = useState(initialParams.get('requestStatus') || 'ALL');
  const [assetQuery, setAssetQuery] = useState(initialParams.get('assetQuery') || '');
  const [assetDepartment, setAssetDepartment] = useState(initialParams.get('assetDepartment') || 'ALL');
  const [activityQuery, setActivityQuery] = useState(initialParams.get('activityQuery') || '');
  const [activityType, setActivityType] = useState(initialParams.get('activityType') || 'ALL');
  const [itemPage, setItemPage] = useState(Math.max(1, Number(initialParams.get('page')) || 1));
  const [locationDetailId, setLocationDetailId] = useState(null);
  const [locationQuery, setLocationQuery] = useState('');
  const [locationPage, setLocationPage] = useState(1);
  const [category, setCategory] = useState(Object.keys(data?.categories || {})[0] || '');
  const [itemQuery, setItemQuery] = useState(initialParams.get('q') || initialParams.get('itemQuery') || '');
  const categories = data?.categories || {};
  useEffect(() => {
    if (!category && Object.keys(categories).length) setCategory(Object.keys(categories)[0]);
  }, [category, categories]);
  useEffect(() => {
    if (!view) return;
    setSection(view === 'requests' || view === 'requisitions' ? 'requests' : view === 'assets' ? 'assets' : view === 'activity' ? 'activity' : 'stock');
    setStockView(['reorder', 'counts', 'returns', 'locations'].includes(view) ? view : 'catalogue');
  }, [view]);
  useEffect(() => {
    fetch('/api/portal/locations', { credentials: 'same-origin' })
      .then((response) => response.ok ? response.json() : { locations: [] })
      .then((payload) => setLocationStock(payload.locations || []))
      .catch(() => setLocationStock([]));
  }, [role, data]);
  useEffect(() => {
    getJson('/api/portal/stock-counts')
      .then((payload) => setStockCounts(payload.stock_counts || []))
      .catch(() => setStockCounts([]));
    getJson('/api/portal/supplier-returns')
      .then((payload) => setSupplierReturns(payload.supplier_returns || []))
      .catch(() => setSupplierReturns([]));
  }, [data]);
  const stockStateFor = (item) => {
    if (!item.is_active) return 'inactive';
    const qty = Number(item.current_stock || 0);
    if (qty <= 0) return 'out';
    if (qty <= Number(item.reorder_level || 0)) return 'low';
    return 'ok';
  };
  const visibleItems = useMemo(() => {
    const term = itemQuery.trim().toLowerCase();
    const filtered = (data?.items || []).filter((item) => {
      const state = stockStateFor(item);
      return (tab === 'all' || (tab === 'consumable' && item.is_consumable) || (tab === 'durable' && !item.is_consumable))
        && (categoryFilter === 'ALL' || item.category === categoryFilter)
        && (subcategoryFilter === 'ALL' || item.subcategory === subcategoryFilter)
        && (locationFilter === 'ALL' || (item.location || 'Unassigned') === locationFilter)
        && (supplierFilter === 'ALL' || (item.preferred_supplier || 'Unassigned') === supplierFilter)
        && (departmentFilter === 'ALL' || (item.department || 'Unassigned') === departmentFilter)
        && (stockFilter === 'ALL' || state === stockFilter)
        && (activeFilter === 'ALL' || (activeFilter === 'active' ? item.is_active : !item.is_active))
        && (costFilter === 'ALL' || (costFilter === 'missing' ? !item.unit_cost : Boolean(item.unit_cost)))
        && (!term || `${item.name} ${item.category} ${item.subcategory} ${item.location || ''} ${item.preferred_supplier || ''} ${item.department || ''}`.toLowerCase().includes(term));
    });
    const sorted = [...filtered];
    const byName = (a, b) => a.name.localeCompare(b.name);
    if (sortBy === 'name-desc') sorted.sort((a, b) => byName(b, a));
    else if (sortBy === 'stock-asc') sorted.sort((a, b) => Number(a.current_stock) - Number(b.current_stock) || byName(a, b));
    else if (sortBy === 'stock-desc') sorted.sort((a, b) => Number(b.current_stock) - Number(a.current_stock) || byName(a, b));
    else if (sortBy === 'value-desc') sorted.sort((a, b) => Number(b.stock_value || 0) - Number(a.stock_value || 0) || byName(a, b));
    else if (sortBy === 'value-asc') sorted.sort((a, b) => Number(a.stock_value || 0) - Number(b.stock_value || 0) || byName(a, b));
    else if (sortBy === 'urgency') sorted.sort((a, b) => (Number(a.current_stock) - Number(a.reorder_level)) - (Number(b.current_stock) - Number(b.reorder_level)) || byName(a, b));
    else sorted.sort(byName);
    return sorted;
  }, [data, itemQuery, tab, categoryFilter, subcategoryFilter, locationFilter, supplierFilter, departmentFilter, stockFilter, activeFilter, costFilter, sortBy]);
  const itemPageCount = Math.max(1, Math.ceil(visibleItems.length / pageSize));
  const safeItemPage = Math.min(itemPage, itemPageCount);
  const itemPageItems = visibleItems.slice((safeItemPage - 1) * pageSize, safeItemPage * pageSize);
  const hasActiveFilters = tab !== 'all' || itemQuery.trim() || [categoryFilter, subcategoryFilter, locationFilter, supplierFilter, departmentFilter, stockFilter, activeFilter, costFilter].some((value) => value !== 'ALL');
  const clearCatalogueFilters = () => {
    setTab('all');
    setItemQuery('');
    setCategoryFilter('ALL');
    setSubcategoryFilter('ALL');
    setLocationFilter('ALL');
    setSupplierFilter('ALL');
    setDepartmentFilter('ALL');
    setStockFilter('ALL');
    setActiveFilter('ALL');
    setCostFilter('ALL');
    setSortBy('name-asc');
    setItemPage(1);
  };
  useEffect(() => {
    setItemPage(1);
  }, [itemQuery, tab, categoryFilter, subcategoryFilter, locationFilter, supplierFilter, departmentFilter, stockFilter, activeFilter, costFilter, sortBy, pageSize]);
  useEffect(() => {
    if (!data?.items || reorderInitialized.current) return;
    reorderInitialized.current = true;
    setReorderSelectedIds(data.items.filter((item) => item.is_active && Number(item.current_stock) <= Number(item.reorder_level)).map((item) => item.id));
  }, [data]);
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const setParam = (key, value, fallback) => {
      if (value && value !== fallback) params.set(key, value);
      else params.delete(key);
    };
    setParam('section', section, 'stock');
    setParam('tool', stockView, 'catalogue');
    setParam('type', tab, 'all');
    setParam('q', itemQuery.trim(), '');
    setParam('category', categoryFilter, 'ALL');
    setParam('subcategory', subcategoryFilter, 'ALL');
    setParam('location', locationFilter, 'ALL');
    setParam('supplier', supplierFilter, 'ALL');
    setParam('department', departmentFilter, 'ALL');
    setParam('stock', stockFilter, 'ALL');
    setParam('active', activeFilter, 'ALL');
    setParam('cost', costFilter, 'ALL');
    setParam('sort', sortBy, 'name-asc');
    setParam('pageSize', String(pageSize), '12');
    setParam('page', String(safeItemPage), '1');
    setParam('item', detailItemId ? String(detailItemId) : '', '');
    setParam('requestQuery', requestQuery.trim(), '');
    setParam('requestStatus', requestStatus, 'ALL');
    setParam('assetQuery', assetQuery.trim(), '');
    setParam('assetDepartment', assetDepartment, 'ALL');
    setParam('activityQuery', activityQuery.trim(), '');
    setParam('activityType', activityType, 'ALL');
    params.delete('view');
    const query = params.toString();
    window.history.replaceState({}, '', `${window.location.pathname}${query ? `?${query}` : ''}`);
  }, [section, stockView, tab, itemQuery, categoryFilter, subcategoryFilter, locationFilter, supplierFilter, departmentFilter, stockFilter, activeFilter, costFilter, sortBy, pageSize, safeItemPage, detailItemId, requestQuery, requestStatus, assetQuery, assetDepartment, activityQuery, activityType]);

  if (!data) return <InventoryLoading />;
  const consumables = data.items.filter((item) => item.is_consumable);
  const durable = data.items.filter((item) => !item.is_consumable);
  const lowStockItems = data.items.filter(
    (item) => item.is_active
      && Number(item.current_stock) <= Number(item.reorder_level)
  );
  const activeSuppliers = (data.suppliers || []).filter(
    (supplier) => supplier.is_active
  );
  const detailItem = detailItemId ? (data.items || []).find((item) => String(item.id) === String(detailItemId)) : null;
  const detailLocations = detailItem ? locationStock.map((location) => {
    const entry = (location.items || []).find((row) => String(row.id) === String(detailItem.id));
    return entry ? { name: location.name, quantity: entry.quantity, value: entry.value, unit_of_measure: entry.unit_of_measure } : null;
  }).filter(Boolean) : [];
  const detailMovements = detailItem ? (data.movements || []).filter((movement) => movement.item === detailItem.name).slice(0, 8) : [];
  const uniqueValues = (values) => [...new Set(values.filter(Boolean))].sort((a, b) => a.localeCompare(b));
  const filterLocations = uniqueValues(data.items.map((item) => item.location || 'Unassigned'));
  const filterSuppliers = uniqueValues(data.items.map((item) => item.preferred_supplier || 'Unassigned'));
  const filterDepartments = uniqueValues(data.items.map((item) => item.department || 'Unassigned'));
  const filterSubcategories = categoryFilter === 'ALL' ? uniqueValues(data.items.map((item) => item.subcategory)) : (categories[categoryFilter] || []);
  const suggestedOrderQty = (item) => Math.max(Number(item.reorder_level) * 2 - Number(item.current_stock), Number(item.reorder_level));
  const selectedReorderItems = lowStockItems.filter((item) => reorderSelectedIds.includes(item.id));
  const reorderEstimate = selectedReorderItems.reduce((sum, item) => sum + (item.unit_cost ? suggestedOrderQty(item) * Number(item.unit_cost) : 0), 0);
  const reorderMissingCost = selectedReorderItems.filter((item) => !item.unit_cost).length;
  const visibleRequests = (data.requisitions || []).filter((request) => (
    (requestStatus === 'ALL' || request.status === requestStatus)
    && (!requestQuery.trim() || `${request.id} ${request.item} ${request.requester} ${request.department}`.toLowerCase().includes(requestQuery.trim().toLowerCase()))
  ));
  const assetDepartments = uniqueValues((data.active_assets || []).map((asset) => asset.department));
  const visibleAssets = (data.active_assets || []).filter((asset) => (
    (assetDepartment === 'ALL' || (asset.department || 'Unassigned') === assetDepartment)
    && (!assetQuery.trim() || `${asset.item} ${asset.borrower} ${asset.department || ''}`.toLowerCase().includes(assetQuery.trim().toLowerCase()))
  ));
  const visibleMovements = (data.movements || []).filter((movement) => (
    (activityType === 'ALL' || movement.movement_type === activityType)
    && (!activityQuery.trim() || `${movement.item} ${movement.reference || ''} ${movement.department || ''}`.toLowerCase().includes(activityQuery.trim().toLowerCase()))
  ));
  const locationDetail = locationStock.find(
    (location) => location.id === locationDetailId
  );
  const locationItems = (locationDetail?.items || []).filter(
    (entry) => entry.name.toLowerCase().includes(locationQuery.toLowerCase())
  ).sort((a, b) => a.name.localeCompare(b.name));
  const locationPageCount = Math.max(1, Math.ceil(locationItems.length / 20));
  const locationPageItems = locationItems.slice(
    (locationPage - 1) * 20, locationPage * 20
  );
  const returnAsset = (data.active_assets || []).find(
    (asset) => asset.id === returnAssetId
  );
  const rejectRequest = (data.requisitions || []).find(
    (request) => request.id === rejectRequestId
  );
  const editItem = (data.items || []).find(
    (item) => item.id === editItemId
  );
  const moveItem = (data.items || []).find(
    (item) => item.id === moveItemId
  );
  const editLocation = (data.locations || []).find(
    (location) => location.id === editLocationId
  );
  const actionItem = (data.items || []).find(
    (item) => item.id === actionItemId
  );
  const rejectCount = stockCounts.find(
    (count) => count.id === rejectCountId
  );
  const returnSupplierItem = (data.items || []).find(
    (item) => item.id === returnSupplierItemId
  );
  const pendingStockCountCount = stockCounts.filter(
    (count) => count.status === 'PENDING'
  ).length;
  const moveBalances = locationStock.map((location) => {
    const entry = (location.items || []).find((row) => row.id === moveItemId);
    return { ...location, quantity: Number(entry?.quantity || 0) };
  }).filter((location) => location.quantity > 0);
  const moveSource = moveBalances.find((location) => String(location.id) === String(moveSourceId));
  const moveDestinations = (data.locations || []).filter(
    (location) => location.is_active && String(location.id) !== String(moveSourceId)
  );
  const openMoveStock = (item) => {
    const balances = locationStock.map((location) => {
      const entry = (location.items || []).find((row) => row.id === item.id);
      return { ...location, quantity: Number(entry?.quantity || 0) };
    }).filter((location) => location.quantity > 0);
    const source = balances.find((location) => location.id === item.location_id) || balances[0];
    const destination = (data.locations || []).find(
      (location) => location.is_active && location.id !== source?.id
    );
    setMoveItemId(item.id);
    setMoveSourceId(source ? String(source.id) : '');
    setMoveDestinationId(destination ? String(destination.id) : '');
  };
  const renderStockActions = (item) => <span className="stock-row-actions">
    <button type="button" className="text-button" onClick={() => setDetailItemId(item.id)}>Details</button>
    {role === 'admin' && <button type="button" className="text-button stock-actions-button" onClick={() => setActionItemId(item.id)}>Actions <ChevronDown size={13} /></button>}
  </span>;
  const openReceiveStock = (item) => {
    setDetailItemId(null);
    setActionItemId(null);
    setReceiveItemId(item?.id ? String(item.id) : '');
    setModal('receive');
  };

  return (
    <section className="page-content inventory-content">
      <header className="inventory-hero">
        <div>
          <h1>Inventory</h1>
          <p>Find stock, review requests, and manage durable assets.</p>
        </div>
        <div className="header-actions"><a className="secondary-button" href="/export_inventory_csv" download>Export items</a>{role === 'admin' && <button className="primary-button" onClick={() => setModal('add')}><Plus size={16} /> Add store item</button>}</div>
      </header>
      <section className="inventory-ledger" aria-label="Inventory summary">
        <button type="button" className={`ledger-cell ledger-action ${section === 'stock' && stockView === 'catalogue' && tab === 'all' ? 'ledger-action-selected' : ''}`} aria-pressed={section === 'stock' && stockView === 'catalogue' && tab === 'all'} onClick={() => { setSection('stock'); setStockView('catalogue'); setTab('all'); }}><span className="ledger-label">Stock value</span><strong className="ledger-value">{currency.format(Number(data.summary?.total_value ?? 0))}</strong><small className="ledger-detail">{data.items.length} items · View catalogue</small></button>
        <button type="button" className={`ledger-cell ledger-action ${section === 'stock' && stockView === 'catalogue' && tab === 'consumable' ? 'ledger-action-selected' : ''}`} aria-pressed={section === 'stock' && stockView === 'catalogue' && tab === 'consumable'} onClick={() => { setSection('stock'); setStockView('catalogue'); setTab('consumable'); }}><span className="ledger-label">Consumable value</span><strong className="ledger-value">{currency.format(Number(data.summary?.consumable_value ?? 0))}</strong><small className="ledger-detail">{consumables.length} consumable items · View</small></button>
        <button type="button" className={`ledger-cell ledger-action ${section === 'assets' ? 'ledger-action-selected' : ''}`} aria-pressed={section === 'assets'} onClick={() => setSection('assets')}><span className="ledger-label">Durable asset value</span><strong className="ledger-value">{currency.format(Number(data.summary?.durable_value ?? 0))}</strong><small className="ledger-detail">{durable.length} {durable.length === 1 ? 'item' : 'items'} · {currency.format(Number(data.summary?.assets_out_value ?? 0))} out</small></button>
        <button type="button" className={`ledger-cell ledger-action ${lowStockItems.length ? 'ledger-alert' : ''} ${section === 'stock' && stockView === 'reorder' ? 'ledger-action-selected' : ''}`} aria-pressed={section === 'stock' && stockView === 'reorder'} onClick={() => { setSection('stock'); setStockView('reorder'); }}><span className="ledger-label">Low stock</span><strong className="ledger-value">{lowStockItems.length}</strong><small className="ledger-detail">{currency.format(Number(data.summary?.low_stock_value ?? 0))} at risk · View reorder</small></button>
      </section>

      <div className="inventory-tabs" role="tablist" aria-label="Inventory views">
        {[
          ['stock', 'Catalogue', data.items.length],
          ['requests', 'Requests', data.requisitions.filter((entry) => entry.status === 'PENDING').length],
          ['assets', 'Assets', data.active_assets.length],
          ['activity', 'Activity', data.movements.length]
        ].map(([id, label, count]) => <button key={id} type="button" role="tab" aria-selected={section === id} className={section === id ? 'inventory-tab-current' : ''} onClick={() => { setSection(id); if (id === 'stock') setStockView('catalogue'); }}>{label}<span>{count}</span></button>)}
        {section === 'stock' && <details className="stock-tools-menu">
          <summary className="secondary-button">Stock tools: {{ catalogue: 'Catalogue', locations: 'Locations', reorder: 'Reorder', counts: 'Stock counts', returns: 'Supplier returns' }[stockView]} <ChevronDown size={14} /></summary>
          <div className="stock-tools-panel">
            {[['catalogue', 'Catalogue', data.items.length], ['locations', 'Store locations', locationStock.length], ['reorder', 'Reorder worklist', lowStockItems.length], ['counts', 'Stock counts', pendingStockCountCount], ['returns', 'Supplier returns', supplierReturns.length]].map(([id, label, count]) => <button key={id} type="button" className={stockView === id ? 'stock-tool-current' : ''} onClick={(event) => { setStockView(id); event.currentTarget.closest('details').open = false; }}>{label}{count ? <span>{count}</span> : null}</button>)}
          </div>
        </details>}
      </div>

      {section === 'stock' && stockView === 'reorder' && <>
      <section className="section-card">
        <div className="section-title"><div><h2>Reorder worklist</h2><p>Select active items at or below reorder level, then create a draft LPO.</p></div></div>
        {role === 'admin' ? (lowStockItems.length ? <form action="/reorder/create_lpo" method="post" onSubmit={onSubmit}>
          <div className="table-wrap"><table><thead><tr><th><input type="checkbox" checked={selectedReorderItems.length === lowStockItems.length} onChange={(event) => setReorderSelectedIds(event.target.checked ? lowStockItems.map((item) => item.id) : [])} aria-label="Select all reorder items" /></th><th>Item</th><th>On hand</th><th>Reorder level</th><th>Suggested order</th><th>Unit cost</th><th>Preferred supplier</th></tr></thead><tbody>
            {lowStockItems.map((item) => <tr key={item.id}><td><input type="checkbox" name="item_ids[]" value={item.id} checked={reorderSelectedIds.includes(item.id)} onChange={(event) => setReorderSelectedIds((current) => event.target.checked ? [...new Set([...current, item.id])] : current.filter((id) => id !== item.id))} aria-label={`Order ${item.name}`} /></td><td>{item.name}<small>{item.category}</small></td><td>{formatQty(item.current_stock)} {item.unit_of_measure}</td><td>{formatQty(item.reorder_level)}</td><td>{formatQty(suggestedOrderQty(item))} {item.unit_of_measure}</td><td>{item.unit_cost ? currency.format(Number(item.unit_cost)) : <span className="danger-text">Set cost first</span>}</td><td>{item.preferred_supplier || '—'}</td></tr>)}
          </tbody></table></div>
          <div className="reorder-action-bar">
            <div className="reorder-summary"><strong>{selectedReorderItems.length} selected</strong><span>Estimated {currency.format(reorderEstimate)}{reorderMissingCost ? ` · ${reorderMissingCost} missing cost` : ''}</span></div>
            <label>Supplier<select name="supplier_id" defaultValue=""><option value="">Unassigned supplier</option>{activeSuppliers.map((supplier) => <option key={supplier.id} value={supplier.id}>{supplier.name}</option>)}</select></label>
            <FormField label="Buyer / caretaker" name="caretaker_name" maxLength="100" required />
            <button className="primary-button" type="submit" disabled={!selectedReorderItems.length}>Create draft LPO</button>
          </div>
        </form> : <p className="muted">No active items are below reorder level.</p>) : <p className="muted">Administrator access is required to create reorder LPOs.</p>}
      </section>
      </>}

      {section === 'stock' && stockView === 'counts' && <section className="section-card">
        <div className="section-title"><div><h2>Stock counts awaiting second-person approval</h2><p>Counted quantities are compared with book stock; adjustments post only after a different administrator approves</p></div></div>{role === 'admin' && <button type="button" className="secondary-button" onClick={() => { setCountRows([0]); setModal('count'); }}><Plus size={15} /> New stock count</button>}
        <div className="table-wrap"><table><thead><tr><th>Reference</th><th>Submitted</th><th>Summary</th><th>Status</th><th>Actions</th></tr></thead><tbody>
          {stockCounts.length ? stockCounts.map((count) => {
            const changedLines = (count.lines || []).filter((line) => Number(line.difference) !== 0);
            const valueImpact = (count.lines || []).reduce((sum, line) => sum + Number(line.value_difference || 0), 0);
            const expanded = expandedCountId === count.id;
            return (
              <React.Fragment key={count.id}>
                <tr>
                  <td className="mono">{count.reference}<small>{count.created_by || '—'}</small></td>
                  <td>{formatDate(count.created_at)}<small>{count.notes || ''}</small></td>
                  <td>{plural(count.lines?.length || 0, 'line')}<small>{changedLines.length} variance{changedLines.length === 1 ? '' : 's'} · {currency.format(valueImpact)} impact</small></td>
                  <td><Status value={count.status} />{count.approved_by && <small>Approved by {count.approved_by}</small>}{count.rejection_reason && <small className="rejection-note">{count.rejection_reason}</small>}</td>
                  <td><div className="row-actions">
                    <button type="button" className="text-button" aria-expanded={expanded} onClick={() => setExpandedCountId(expanded ? null : count.id)}>{expanded ? 'Hide details' : 'View details'}</button>
                    {count.status === 'PENDING' && role === 'admin' && (count.created_by === user ? <span className="muted">Second administrator required</span> : <>
                      <form action={`/inventory/stock-counts/${count.id}/approve`} method="post" onSubmit={onSubmit}><button className="text-button success-text"><Check size={14} /> Approve and post</button></form>
                      <button type="button" className="text-button danger-text" onClick={() => setRejectCountId(count.id)}>Reject</button>
                    </>)}
                  </div></td>
                </tr>
                {expanded && <tr className="stock-count-detail-row"><td colSpan={5}>
                  <div className="table-wrap stock-count-detail-table"><table>
                    <thead><tr><th>Item</th><th className="num">System</th><th className="num">Counted</th><th className="num">Difference</th><th>Reason</th><th className="num">Value impact</th><th>Note</th></tr></thead>
                    <tbody>{(count.lines || []).map((line) => <tr key={line.id}><td>{line.item}</td><td className="num">{formatQty(line.system_quantity)} {line.unit_of_measure || ''}</td><td className="num">{formatQty(line.counted_quantity)} {line.unit_of_measure || ''}</td><td className={`num ${Number(line.difference) ? 'danger-text' : ''}`}>{Number(line.difference) > 0 ? '+' : ''}{formatQty(line.difference)}</td><td>{line.reason_code?.replaceAll('_', ' ') || '—'}</td><td className="num">{line.value_difference ? currency.format(Number(line.value_difference)) : '—'}</td><td>{line.note || '—'}</td></tr>)}</tbody>
                  </table></div>
                </td></tr>}
              </React.Fragment>
            );
          }) : <EmptyRow columns={5} text="No stock counts submitted yet." />}
        </tbody></table></div>
      </section>}

      {section === 'stock' && stockView === 'returns' && <section className="section-card">
        <div className="section-title"><div><h2>Supplier returns</h2><p>Stock returned to suppliers with credit note references and movement history</p></div></div>
        <div className="table-wrap"><table><thead><tr><th>Reference</th><th>Date</th><th>Item</th><th>Supplier</th><th>Quantity</th><th>Value</th><th>Credit note</th><th>Reason</th></tr></thead><tbody>
          {supplierReturns.length ? supplierReturns.map((record) => <tr key={record.id}><td className="mono">{record.reference}</td><td>{formatDate(record.created_at)}</td><td>{record.item}<small>{record.created_by || '—'}</small></td><td>{record.supplier || '—'}</td><td>{record.quantity} {record.unit_of_measure || ''}</td><td>{record.total_value ? currency.format(Number(record.total_value)) : '—'}</td><td>{record.credit_note_ref || '—'}</td><td>{record.reason}</td></tr>) : <EmptyRow columns={8} text="No supplier returns recorded." />}
        </tbody></table></div>
      </section>}

      {section === 'requests' && <section className="section-card">
        <div className="section-title"><div><h2>Store requisitions</h2><p>{visibleRequests.length} shown · An administrator reviews each request before stock is issued</p></div><button className="secondary-button" onClick={() => setModal('request')}><Plus size={16} /> New request</button></div>
        <div className="stock-list-filters">
          <label className="table-search"><Search size={15} /><input value={requestQuery} onChange={(event) => setRequestQuery(event.target.value)} placeholder="Search request, item, or requester" aria-label="Search requisitions" /></label>
          <label>Status<select value={requestStatus} onChange={(event) => setRequestStatus(event.target.value)} aria-label="Filter requisitions by status"><option value="ALL">All statuses</option><option value="PENDING">Pending</option><option value="ISSUED">Issued</option><option value="REJECTED">Rejected</option></select></label>
        </div>
        <div className="table-wrap">
          <table><thead><tr><th>Request ID</th><th>Requester</th><th>Department</th><th>Item</th><th>Quantity</th><th>Value</th><th>Status</th><th>Actions</th></tr></thead>
            <tbody>{visibleRequests.length ? visibleRequests.map((request) => <tr key={request.id}><td className="mono">#{request.id}</td><td>{request.requester}</td><td>{request.department}</td><td>{request.item}</td><td>{formatQty(request.quantity)} {request.unit_of_measure}</td><td>{request.value ? currency.format(Number(request.value)) : '—'}</td><td><Status value={request.status} />{request.rejection_reason && <small className="rejection-note">{request.rejection_reason}</small>}</td><td>{request.status === 'PENDING' && role === 'admin' ? <div className="row-actions"><form action={`/store/approve-issue/${request.id}`} method="post" onSubmit={onSubmit}><button className="text-button success-text"><Check size={14} /> Approve and issue</button></form><button type="button" className="text-button danger-text" onClick={() => setRejectRequestId(request.id)}>Reject</button></div> : <span className="muted">—</span>}</td></tr>) : <EmptyRow columns={8} text="No requisitions match this filter." />}</tbody>
          </table>
        </div>
      </section>}

      {section === 'assets' && <>
      <section className="section-card">
        <div className="section-title"><div><h2>Durable assets</h2><p>{visibleAssets.length} currently out · Administrators inspect each return</p></div>{role === 'admin' && <button className="secondary-button" onClick={() => setModal('transfer')}><ArrowLeftRight size={16} /> Record asset issue</button>}</div>
        <div className="stock-list-filters">
          <label className="table-search"><Search size={15} /><input value={assetQuery} onChange={(event) => setAssetQuery(event.target.value)} placeholder="Search asset or borrower" aria-label="Search assets" /></label>
          <label>Department<select value={assetDepartment} onChange={(event) => setAssetDepartment(event.target.value)} aria-label="Filter assets by department"><option value="ALL">All departments</option>{assetDepartments.map((dept) => <option key={dept} value={dept}>{dept}</option>)}</select></label>
        </div>
        <div className="table-wrap">
          <table><thead><tr><th>Asset</th><th>Borrowed by</th><th>Department</th><th>Quantity</th><th>Value</th><th>Date out</th><th>Status</th><th>Returns</th></tr></thead>
            <tbody>{visibleAssets.length ? visibleAssets.map((asset) => <tr key={asset.id}><td>{asset.item}</td><td>{asset.borrower}</td><td>{asset.department}</td><td>{formatQty(asset.quantity)} {asset.unit_of_measure}</td><td>{asset.value ? currency.format(Number(asset.value)) : '—'}</td><td>{formatDate(asset.borrowed_at)}</td><td><Status value={asset.status || 'OUT'} /></td><td>{asset.transfer_id ? <a className="text-button" href="/transfers">Reconcile via {asset.transfer_id}</a> : role === 'admin' ? <button type="button" className="text-button success-text" onClick={() => setReturnAssetId(asset.id)}>Record return</button> : <span className="muted">Admin inspection required</span>}</td></tr>) : <EmptyRow columns={8} text="No assets match this filter." />}</tbody>
          </table>
        </div>
      </section>
      </>}

      {section === 'stock' && stockView === 'locations' && <section className="section-card">
        <div className="section-title"><div><h2>Store locations</h2><p>Stock by location, from recorded movements</p></div></div>{role === 'admin' && <button className="secondary-button" onClick={() => setModal('location')}><Plus size={15} /> Add location</button>}
        <DataTable headers={['Location', 'Items', 'Stock value', 'Actions']}>
          {locationStock.length ? locationStock.map((location) => <tr key={location.id}><td>{location.name}<small>{location.is_active ? 'Active' : 'Inactive'}</small></td><td>{location.item_count}</td><td>{currency.format(Number(location.total_value || 0))}</td><td><div className="row-actions"><button type="button" className="text-button" onClick={() => { setLocationDetailId(location.id); setLocationQuery(''); setLocationPage(1); }}>View items</button>{role === 'admin' && <RowActionMenu label="Manage" title="Manage store location"><button type="button" className="menu-item" onClick={() => setEditLocationId(location.id)}>Edit location</button><form action={`/inventory/locations/${location.id}/delete`} method="post" onSubmit={(event) => { void confirmAndSubmit(event, onSubmit, { title: `Delete ${location.name}?`, message: 'Locations with stock or history cannot be deleted.', confirmLabel: 'Delete location', destructive: true }); }}><button className="menu-item danger-text">Delete location</button></form></RowActionMenu>}</div></td></tr>) : <EmptyRow columns={4} text="No store locations yet." />}
        </DataTable>
      </section>}

      {section === 'stock' && stockView === 'catalogue' && <section className="section-card">
        <div className="section-title"><div><h2>Catalogue</h2><p>{visibleItems.length} of {data.items.length} items shown</p></div><div className="header-actions">
          {role === 'admin' && <button type="button" className="secondary-button" onClick={() => openReceiveStock(null)}><ArrowDownToLine size={15} /> Receive stock</button>}
          {role === 'admin' && <ActionMenu label="Stock actions"><a className="menu-item" href="/inventory/import">Import items</a><button type="button" className="menu-item" onClick={() => setModal('location')}>Add location</button><button type="button" className="menu-item" onClick={() => { setCountRows([0]); setModal('count'); }}>New stock count</button></ActionMenu>}
        </div></div>
        <div className="stock-toolbar">
          <div className="tabs"><button className={tab === 'all' ? 'tab-current' : ''} onClick={() => setTab('all')}>All items <span>{data.items.length}</span></button><button className={tab === 'consumable' ? 'tab-current' : ''} onClick={() => setTab('consumable')}>Consumables <span>{consumables.length}</span></button><button className={tab === 'durable' ? 'tab-current' : ''} onClick={() => setTab('durable')}>Durable assets <span>{durable.length}</span></button></div>
          <div className="stock-toolbar-right"><label className="table-search stock-search"><Search size={16} /><input value={itemQuery} onChange={(event) => setItemQuery(event.target.value)} placeholder="Search name, category, location, supplier…" aria-label="Search catalogue" /></label></div>
        </div>
        <div className="stock-filters" aria-label="Catalogue filters">
          <label>Category<select value={categoryFilter} onChange={(event) => { setCategoryFilter(event.target.value); setSubcategoryFilter('ALL'); }}><option value="ALL">All categories</option>{Object.keys(categories).map((name) => <option key={name} value={name}>{name}</option>)}</select></label>
          <label>Subcategory<select value={subcategoryFilter} onChange={(event) => setSubcategoryFilter(event.target.value)}><option value="ALL">All subcategories</option>{filterSubcategories.map((name) => <option key={name} value={name}>{name}</option>)}</select></label>
          <label>Location<select value={locationFilter} onChange={(event) => setLocationFilter(event.target.value)}><option value="ALL">All locations</option>{filterLocations.map((name) => <option key={name} value={name}>{name}</option>)}</select></label>
          <label>Supplier<select value={supplierFilter} onChange={(event) => setSupplierFilter(event.target.value)}><option value="ALL">All suppliers</option>{filterSuppliers.map((name) => <option key={name} value={name}>{name}</option>)}</select></label>
          <label>Department<select value={departmentFilter} onChange={(event) => setDepartmentFilter(event.target.value)}><option value="ALL">All departments</option>{filterDepartments.map((name) => <option key={name} value={name}>{name}</option>)}</select></label>
          <label>Stock<select value={stockFilter} onChange={(event) => setStockFilter(event.target.value)}><option value="ALL">Any stock level</option><option value="ok">OK</option><option value="low">Low stock</option><option value="out">Out of stock</option><option value="inactive">Inactive</option></select></label>
          <label>Item status<select value={activeFilter} onChange={(event) => setActiveFilter(event.target.value)}><option value="ALL">Active + inactive</option><option value="active">Active only</option><option value="inactive">Inactive only</option></select></label>
          <label>Cost<select value={costFilter} onChange={(event) => setCostFilter(event.target.value)}><option value="ALL">Any cost status</option><option value="missing">Missing cost</option><option value="has">Has cost</option></select></label>
          <label>Sort by<select value={sortBy} onChange={(event) => setSortBy(event.target.value)}><option value="name-asc">Name A–Z</option><option value="name-desc">Name Z–A</option><option value="stock-asc">Stock low–high</option><option value="stock-desc">Stock high–low</option><option value="value-desc">Stock value high–low</option><option value="value-asc">Stock value low–high</option><option value="urgency">Most urgent</option></select></label>
        </div>
        {hasActiveFilters && <div className="stock-active-filters">
          <span>{visibleItems.length} matching</span>
          {itemQuery.trim() && <button type="button" onClick={() => setItemQuery('')}>“{itemQuery.trim()}” ×</button>}
          {categoryFilter !== 'ALL' && <button type="button" onClick={() => setCategoryFilter('ALL')}>{categoryFilter} ×</button>}
          {subcategoryFilter !== 'ALL' && <button type="button" onClick={() => setSubcategoryFilter('ALL')}>{subcategoryFilter} ×</button>}
          {locationFilter !== 'ALL' && <button type="button" onClick={() => setLocationFilter('ALL')}>{locationFilter} ×</button>}
          {supplierFilter !== 'ALL' && <button type="button" onClick={() => setSupplierFilter('ALL')}>{supplierFilter} ×</button>}
          {departmentFilter !== 'ALL' && <button type="button" onClick={() => setDepartmentFilter('ALL')}>{departmentFilter} ×</button>}
          {stockFilter !== 'ALL' && <button type="button" onClick={() => setStockFilter('ALL')}>{stockFilter} ×</button>}
          {activeFilter !== 'ALL' && <button type="button" onClick={() => setActiveFilter('ALL')}>{activeFilter} ×</button>}
          {costFilter !== 'ALL' && <button type="button" onClick={() => setCostFilter('ALL')}>{costFilter} ×</button>}
          <button type="button" className="clear-all-filters" onClick={clearCatalogueFilters}>Clear all</button>
        </div>}
        {itemPageItems.length ? <>
          <div className="table-wrap stock-table-wrap"><table className="stock-table"><thead><tr><th>Item and category</th><th>Type</th><th>Stock level</th><th>Location</th><th>Unit cost</th><th>Billing price</th><th>Stock value</th><th>Status</th><th></th></tr></thead><tbody>
          {itemPageItems.map((item) => {
            const state = stockStateFor(item);
            const stateLabel = state === 'out' ? 'Out of stock' : state === 'low' ? 'Low stock' : state === 'inactive' ? 'Inactive' : 'OK';
            return <tr key={item.id} className={item.is_active ? '' : 'stock-row-inactive'}>
              <td className="stock-item-cell"><button type="button" className="stock-item-button" onClick={() => setDetailItemId(item.id)}>{item.name}</button><small>{item.category}{item.subcategory ? ` · ${item.subcategory}` : ''}</small></td>
              <td><span className="type-pill">{item.is_consumable ? 'Consumable' : 'Durable asset'}</span></td>
              <td><div className="stock-level-cell"><div><strong>{formatQty(item.current_stock)} {item.unit_of_measure}</strong><span className={`stock-pill ${state === 'low' ? 'stock-pill-low' : state === 'out' ? 'stock-pill-out' : state === 'inactive' ? 'stock-pill-inactive' : ''}`}>{stateLabel}</span></div><small>Reorder at {formatQty(item.reorder_level)} {item.unit_of_measure}</small></div></td>
              <td>{item.location || <span className="muted">Unassigned</span>}</td>
              <td>{item.unit_cost ? currency.format(Number(item.unit_cost)) : <span className="danger-text">Not set</span>}</td>
              <td>{item.billing_price ? currency.format(Number(item.billing_price)) : <span className="muted">Not billable</span>}</td>
              <td>{item.stock_value ? currency.format(Number(item.stock_value)) : <span className="muted">—</span>}</td>
              <td><span className={`stock-status ${item.is_active ? 'stock-status-active' : ''}`}><i></i>{item.is_active ? 'Active' : 'Inactive'}</span></td>
              <td className="stock-action-cell">{renderStockActions(item)}</td>
            </tr>;
          })}
          </tbody></table></div>
          <div className="stock-grid">
          {itemPageItems.map((item) => {
            const state = stockStateFor(item);
            const stateLabel = state === 'out' ? 'Out of stock' : state === 'low' ? 'Low stock' : state === 'inactive' ? 'Inactive' : 'OK';
            return <article className={`stock-card ${item.is_active ? '' : 'stock-card-inactive'}`} key={item.id}>
              <header className="stock-card-head"><div><span className="type-pill">{item.is_consumable ? 'Consumable' : 'Durable asset'}</span><h3><button type="button" className="stock-item-button" onClick={() => setDetailItemId(item.id)}>{item.name}</button></h3><p>{item.category}{item.subcategory ? ` · ${item.subcategory}` : ''}</p></div>{renderStockActions(item)}</header>
              <div className="stock-card-balance"><div><strong>{formatQty(item.current_stock)} {item.unit_of_measure}</strong><span className={state === 'ok' ? 'success-text' : 'stock-low'}>{stateLabel}</span></div><small>Reorder at {formatQty(item.reorder_level)} {item.unit_of_measure}</small></div>
              <dl className="stock-card-meta"><div><dt>Location</dt><dd>{item.location || 'Unassigned'}</dd></div><div><dt>Unit cost</dt><dd>{item.unit_cost ? currency.format(Number(item.unit_cost)) : '—'}</dd></div><div><dt>Stock value</dt><dd>{item.stock_value ? currency.format(Number(item.stock_value)) : '—'}</dd></div><div><dt>Billing price</dt><dd>{item.billing_price ? currency.format(Number(item.billing_price)) : '—'}</dd></div></dl>
              <footer className="stock-card-foot"><span>{item.department || 'No department'}</span><Status value={item.is_active ? 'ACTIVE' : 'INACTIVE'} /></footer>
            </article>;
          })}
          </div>
        </> : <div className="empty-row">No inventory items match these filters. <button type="button" className="text-button" onClick={clearCatalogueFilters}>Clear filters</button></div>}
        <div className="stock-pagination"><span className="muted">Showing {visibleItems.length ? (safeItemPage - 1) * pageSize + 1 : 0}–{Math.min(safeItemPage * pageSize, visibleItems.length)} of {visibleItems.length}</span><label className="stock-page-size">Per page<select value={pageSize} onChange={(event) => setPageSize(Number(event.target.value))} aria-label="Items per page"><option value="12">12</option><option value="25">25</option><option value="50">50</option></select></label><div className="row-actions"><button type="button" className="secondary-button" disabled={safeItemPage <= 1} onClick={() => setItemPage((page) => Math.max(1, page - 1))}>Previous</button><span className="muted">Page {safeItemPage} of {itemPageCount}</span><button type="button" className="secondary-button" disabled={safeItemPage >= itemPageCount} onClick={() => setItemPage((page) => Math.min(itemPageCount, page + 1))}>Next</button></div></div>
      </section>}

      {section === 'activity' && <>
      <section className="section-card">
        <div className="section-title"><div><h2>Recent stock movements</h2><p>{visibleMovements.length} shown from the latest ledger entries</p></div></div>
        <div className="stock-list-filters">
          <label className="table-search"><Search size={15} /><input value={activityQuery} onChange={(event) => setActivityQuery(event.target.value)} placeholder="Search item, reference, or department" aria-label="Search stock movements" /></label>
          <label>Movement type<select value={activityType} onChange={(event) => setActivityType(event.target.value)} aria-label="Filter by movement type"><option value="ALL">All movements</option>{uniqueValues((data.movements || []).map((movement) => movement.movement_type)).map((type) => <option key={type} value={type}>{type.replaceAll('_', ' ')}</option>)}</select></label>
        </div>
        <div className="table-wrap"><table><thead><tr><th>Date</th><th>Item</th><th>Movement</th><th>Quantity</th><th>Unit cost</th><th>Value</th><th>Balance</th><th>Reference</th><th>Department</th></tr></thead><tbody>{visibleMovements.length ? visibleMovements.map((movement) => <tr key={movement.id}><td>{formatDate(movement.created_at)}</td><td>{movement.item}</td><td><Status value={movement.movement_type} />{movement.reason_code && <small className="rejection-note">{movement.reason_code}</small>}</td><td>{formatQty(movement.quantity)}</td><td>{movement.unit_cost ? currency.format(Number(movement.unit_cost)) : '—'}</td><td>{movement.total_value ? currency.format(Number(movement.total_value)) : '—'}</td><td>{movement.balance_after == null ? '—' : formatQty(movement.balance_after)}</td><td>{movement.reference || '—'}</td><td>{movement.department || '—'}</td></tr>) : <EmptyRow columns={9} text="No stock movements match this filter." />}</tbody></table></div>
      </section>

      <section className="section-card">
        <div className="section-title"><div><h2>Consumable consumption by department</h2><p>Issued quantities use the cost recorded when stock left the store</p></div></div>
        <div className="table-wrap"><table><thead><tr><th>Department</th><th>Issues</th><th>Quantity issued</th><th>Issued value</th></tr></thead><tbody>{data.consumption_by_department.length ? data.consumption_by_department.map((row) => <tr key={row.department}><td>{row.department}</td><td>{row.movements}</td><td>{row.quantity}</td><td>{currency.format(Number(row.value))}</td></tr>) : <EmptyRow columns={4} text="No consumable issues recorded yet." />}</tbody></table></div>
      </section>
      </>}

      {section === 'assets' && data.recovery_cases.length > 0 && <section className="section-card"><div className="section-title"><div><h2>Damage, loss and recovery</h2><p>Review damaged or lost assets and their recovery documents</p></div></div><div className="table-wrap"><table><thead><tr><th>Asset</th><th>Borrower</th><th>Department</th><th>Quantity</th><th>Condition</th><th>Recovery document</th></tr></thead><tbody>{data.recovery_cases.map((record) => <tr key={record.id}><td>{record.item}</td><td>{record.borrower}</td><td>{record.department}</td><td>{record.quantity}</td><td><Status value={record.status} /></td><td>{record.recovery_receivable_reference ? <a className="text-button success-text" href="/recovery_receivables">Receivable {record.recovery_receivable_reference}</a> : record.recovery_expense_id ? <span className="muted">Legacy {record.recovery_expense_id}</span> : role === 'admin' ? <form action={`/assets/recovery/${record.id}`} method="post" onSubmit={onSubmit}><button className="text-button success-text">Raise recovery receivable</button></form> : 'Awaiting administrator'}</td></tr>)}</tbody></table></div></section>}

      {detailItem && <Modal drawer wide title={detailItem.name} description={`${detailItem.category}${detailItem.subcategory ? ` · ${detailItem.subcategory}` : ''} · ${detailItem.is_consumable ? 'Consumable' : 'Durable asset'}`} onClose={() => setDetailItemId(null)}>
        <div className="item-detail">
          <div className="item-detail-summary">
            <div><span>On hand</span><strong>{formatQty(detailItem.current_stock)} {detailItem.unit_of_measure}</strong><small>Reorder at {formatQty(detailItem.reorder_level)}</small></div>
            <div><span>Status</span><strong>{stockStateFor(detailItem) === 'ok' ? 'OK' : stockStateFor(detailItem) === 'low' ? 'Low stock' : stockStateFor(detailItem) === 'out' ? 'Out of stock' : 'Inactive'}</strong><small>{detailItem.is_active ? 'Active item' : 'Inactive item'}</small></div>
            <div><span>Stock value</span><strong>{detailItem.stock_value ? currency.format(Number(detailItem.stock_value)) : '—'}</strong><small>Unit cost {detailItem.unit_cost ? currency.format(Number(detailItem.unit_cost)) : 'not set'}</small></div>
            <div><span>Billing price</span><strong>{detailItem.billing_price ? currency.format(Number(detailItem.billing_price)) : 'Not billable'}</strong><small>{detailItem.department || 'No department'}</small></div>
          </div>

          <section>
            <h3>Stock by location</h3>
            {detailLocations.length ? <div className="item-detail-list">{detailLocations.map((location) => <div key={location.name}><span>{location.name}</span><strong>{formatQty(location.quantity)} {location.unit_of_measure}</strong><small>{currency.format(Number(location.value || 0))}</small></div>)}</div>
              : <p className="muted">{detailItem.location ? `${detailItem.location} · ${formatQty(detailItem.current_stock)} ${detailItem.unit_of_measure}` : 'No location balances recorded.'}</p>}
          </section>

          <section>
            <h3>Purchasing</h3>
            <dl className="item-detail-meta">
              <div><dt>Preferred supplier</dt><dd>{detailItem.preferred_supplier || 'Unassigned'}</dd></div>
              <div><dt>Department</dt><dd>{detailItem.department || 'Unassigned'}</dd></div>
              <div><dt>Purchase unit</dt><dd>{detailItem.purchase_unit || detailItem.unit_of_measure}</dd></div>
              <div><dt>Units per purchase unit</dt><dd>{formatQty(detailItem.units_per_purchase_unit || 1)}</dd></div>
            </dl>
          </section>

          <section>
            <h3>Recent movements</h3>
            {detailMovements.length ? <div className="item-detail-list">{detailMovements.map((movement) => <div key={movement.id}><span>{movement.movement_type.replaceAll('_', ' ')}<small>{formatDate(movement.created_at)}{movement.reference ? ` · ${movement.reference}` : ''}</small></span><strong>{formatQty(movement.quantity)}</strong><small>Bal. {movement.balance_after == null ? '—' : formatQty(movement.balance_after)}</small></div>)}</div>
              : <p className="muted">No recent movements for this item in the loaded ledger.</p>}
          </section>

          {role === 'admin' && <div className="item-detail-actions">
            <button type="button" className="primary-button" onClick={() => openReceiveStock(detailItem)}><ArrowDownToLine size={15} /> Receive stock</button>
            <button type="button" className="secondary-button" onClick={() => { const item = detailItem; setDetailItemId(null); openMoveStock(item); }}>Move stock</button>
            <button type="button" className="secondary-button" onClick={() => { setEditItemId(detailItem.id); setDetailItemId(null); }}>Edit item</button>
            {Number(detailItem.current_stock) > 0 && <button type="button" className="secondary-button" onClick={() => { setReturnSupplierItemId(detailItem.id); setDetailItemId(null); }}>Return to supplier</button>}
          </div>}
        </div>
      </Modal>}

      {returnAsset && <Modal title={`Record return for ${returnAsset.item}`} onClose={() => setReturnAssetId('')}>
        <form action={`/assets/return/${returnAsset.id}`} method="post" onSubmit={(event) => { onSubmit(event).then((saved) => { if (saved) setReturnAssetId(''); }); }} className="form-grid">
          <FormSection title="Return inspection" description="Check the asset before it goes back into stock">
            <label>Condition<select name="condition" defaultValue="GOOD"><option value="GOOD">Good</option><option value="DAMAGED_LOST">Damaged or lost</option></select></label>
            <label className="full">Inspection notes<input name="inspection_notes" maxLength="2000" placeholder="Required when the asset is damaged or lost" /></label>
          </FormSection>
          <ModalActions onCancel={() => setReturnAssetId('')} submitLabel="Record return" />
        </form>
      </Modal>}

      {rejectRequest && <Modal title={`Reject requisition #${rejectRequest.id}`} onClose={() => setRejectRequestId('')}>
        <form action={`/store/reject/${rejectRequest.id}`} method="post" onSubmit={(event) => { onSubmit(event).then((saved) => { if (saved) setRejectRequestId(''); }); }} className="form-grid">
          <FormSection title="Rejection" description={`Tell ${rejectRequest.requester} why the request was rejected.`}>
            <label className="full">Reason<input name="reason" maxLength="500" required placeholder="State the reason for rejection" /></label>
          </FormSection>
          <ModalActions onCancel={() => setRejectRequestId('')} submitLabel="Reject request" destructive />
        </form>
      </Modal>}

      {actionItem && <Modal title={actionItem.name} description="Select an action for this item." onClose={() => setActionItemId(null)}>
        <div className="stock-action-sheet">
          <p className="stock-action-intro">{actionItem.category}{actionItem.subcategory ? ` · ${actionItem.subcategory}` : ''} · {formatQty(actionItem.current_stock)} {actionItem.unit_of_measure} on hand</p>
          <button type="button" className="stock-action-row" onClick={() => openReceiveStock(actionItem)}><span><strong>Receive stock</strong><small>Add stock received from a supplier</small></span><span className="stock-action-chevron">›</span></button>
          <button type="button" className="stock-action-row" onClick={() => { setActionItemId(null); openMoveStock(actionItem); }}><span><strong>Move stock</strong><small>Transfer part of the stock to another store</small></span><span className="stock-action-chevron">›</span></button>
          {Number(actionItem.current_stock) > 0 && <button type="button" className="stock-action-row" onClick={() => { setActionItemId(null); setReturnSupplierItemId(actionItem.id); }}><span><strong>Return to supplier</strong><small>Record stock returned against a supplier credit</small></span><span className="stock-action-chevron">›</span></button>}
          <button type="button" className="stock-action-row" onClick={() => { setActionItemId(null); setEditItemId(actionItem.id); }}><span><strong>Edit item</strong><small>Change item details, prices, or location</small></span><span className="stock-action-chevron">›</span></button>
          <form action={`/inventory/${actionItem.id}/toggle`} method="post" onSubmit={onSubmit}><button type="submit" className="stock-action-row"><span><strong>{actionItem.is_active ? 'Deactivate item' : 'Activate item'}</strong><small>{actionItem.is_active ? 'Hide it from new stock movements' : 'Make it available again'}</small></span><span className="stock-action-chevron">›</span></button></form>
          <form action={`/inventory/${actionItem.id}/delete`} method="post" onSubmit={(event) => { void confirmAndSubmit(event, onSubmit, { title: `Delete ${actionItem.name}?`, message: 'Items with stock history cannot be deleted.', confirmLabel: 'Delete item', destructive: true }); }}><button type="submit" className="stock-action-row stock-action-danger"><span><strong>Delete item</strong><small>Only items with no stock or history</small></span><span className="stock-action-chevron">›</span></button></form>
        </div>
      </Modal>}

      {editLocation && <Modal title={`Edit ${editLocation.name}`} onClose={() => setEditLocationId(null)}>
        <form action={`/inventory/locations/${editLocation.id}/edit`} method="post" onSubmit={onSubmit} className="form-grid">
          <FormSection title="Store location" description="Rename the location or stop it appearing in new movements.">
            <FormField label="Location name" name="name" maxLength="100" defaultValue={editLocation.name} required />
            <label className="location-active"><input type="checkbox" name="is_active" defaultChecked={editLocation.is_active} /> Active location</label>
          </FormSection>
          <ModalActions onCancel={() => setEditLocationId(null)} submitLabel="Save location" />
        </form>
      </Modal>}

      {moveItem && <Modal title={`Move stock for ${moveItem.name}`} onClose={() => setMoveItemId(null)}>
        <form action={`/inventory/${moveItem.id}/move-stock`} method="post" onSubmit={(event) => { onSubmit(event).then((saved) => { if (saved) setMoveItemId(null); }); }} className="form-grid">
          <FormSection title="Stock movement" description="Move part of the stock without changing the total on hand.">
            <label>From location<select name="source_location_id" value={moveSourceId} onChange={(event) => { setMoveSourceId(event.target.value); if (event.target.value === moveDestinationId) { const next = (data.locations || []).find((location) => location.is_active && String(location.id) !== event.target.value); setMoveDestinationId(next ? String(next.id) : ''); } }} required>{moveBalances.map((location) => <option key={location.id} value={location.id}>{location.name} · {location.quantity} {moveItem.unit_of_measure}</option>)}</select></label>
            <label>To location<select name="destination_location_id" value={moveDestinationId} onChange={(event) => setMoveDestinationId(event.target.value)} required>{moveDestinations.map((location) => <option key={location.id} value={location.id}>{location.name}</option>)}</select></label>
            <FormField label={`Quantity (${moveItem.unit_of_measure})`} name="quantity" type="number" min="0.001" max={moveSource?.quantity || 0} step="0.001" defaultValue="1" required />
            <p className="full muted">Available at source: {moveSource ? `${moveSource.quantity} ${moveItem.unit_of_measure}` : 'no stock'}. Total on hand stays {moveItem.current_stock} {moveItem.unit_of_measure}.</p>
          </FormSection>
          <ModalActions onCancel={() => setMoveItemId(null)} submitLabel="Move stock" />
        </form>
      </Modal>}

      {editItem && <Modal wide title={`Edit ${editItem.name}`} onClose={() => setEditItemId('')}>
        <form action={`/inventory/${editItem.id}/edit`} method="post" onSubmit={(event) => { onSubmit(event).then((saved) => { if (saved) setEditItemId(''); }); }} className="form-grid">
          <FormSection title="Item details" description="Name, category, and how the item is tracked">
            <FormField label="Item name" name="name" maxLength="120" defaultValue={editItem.name} required />
            <label>Category<select name="category" defaultValue={editItem.category}>{Object.keys(categories).map((name) => <option key={name}>{name}</option>)}{!Object.keys(categories).includes(editItem.category) && <option value={editItem.category}>{editItem.category}</option>}</select></label>
            <FormField label="Subcategory" name="subcategory" maxLength="60" defaultValue={editItem.subcategory || ''} required />
            <FormField label="Unit of measure" name="unit_of_measure" maxLength="30" defaultValue={editItem.unit_of_measure} required />
            <label>Item type<select name="is_consumable" defaultValue={editItem.is_consumable ? 'true' : 'false'}><option value="true">Consumable</option><option value="false">Durable asset</option></select></label>
          </FormSection>
          <FormSection title="Stock settings" description="Reorder level, prices, supplier, and store location">
            <FormField label="Reorder level" name="reorder_level" type="number" min="0" step="0.001" defaultValue={editItem.reorder_level} required />
            <FormField label="Unit cost (KSh)" name="unit_cost" type="number" min="0" step="0.01" defaultValue={editItem.unit_cost || ''} />
            <FormField label="Guest billing price (KSh)" name="billing_price" type="number" min="0" step="0.01" defaultValue={editItem.billing_price || ''} />
            <label>Preferred supplier<select name="preferred_supplier_id" defaultValue={editItem.preferred_supplier_id || ''}><option value="">No preferred supplier</option>{(data.suppliers || []).map((supplier) => <option key={supplier.id} value={supplier.id}>{supplier.name}</option>)}</select></label>
            <label>Store location<select name="location_id" defaultValue={editItem.location_id || ''}><option value="">Unassigned location</option>{(data.locations || []).map((location) => <option key={location.id} value={location.id}>{location.name}</option>)}</select></label>
            <p className="full muted">Current stock is {editItem.current_stock} {editItem.unit_of_measure}. Use Physical count to change stock.</p>
          </FormSection>
          <FormSection title="Purchasing" description="How the item is bought and converted to base units">
            <FormField label="Purchase unit" name="purchase_unit" maxLength="30" defaultValue={editItem.purchase_unit || 'Units'} required />
            <FormField label="Units per purchase unit" name="units_per_purchase_unit" type="number" min="0.001" step="0.001" defaultValue={editItem.units_per_purchase_unit || 1} required />
          </FormSection>
          <ModalActions onCancel={() => setEditItemId('')} submitLabel="Save item" />
        </form>
      </Modal>}

      {locationDetail && <Modal wide title={`${locationDetail.name} stock`} onClose={() => setLocationDetailId(null)}>
        <div className="location-detail">
          <div className="location-detail-head">
            <label className="catalog-search"><Search size={16} /><input value={locationQuery} onChange={(event) => { setLocationQuery(event.target.value); setLocationPage(1); }} placeholder="Search items in this location" /></label>
            <span className="muted">{plural(locationItems.length, 'item')} worth {currency.format(Number(locationDetail.total_value || 0))}</span>
          </div>
          <div className="table-wrap">
            <table><thead><tr><th>Item</th><th>Quantity</th><th>Value</th></tr></thead><tbody>
              {locationPageItems.length ? locationPageItems.map((entry) => <tr key={entry.id}><td>{entry.name}</td><td>{entry.quantity} {entry.unit_of_measure}</td><td>{currency.format(Number(entry.value || 0))}</td></tr>) : <EmptyRow columns={3} text="No matching items in this location." />}
            </tbody></table>
          </div>
          <div className="location-pagination">
            <button type="button" className="secondary-button" disabled={locationPage <= 1} onClick={() => setLocationPage((page) => page - 1)}>Previous</button>
            <span className="muted">Page {locationPage} of {locationPageCount}</span>
            <button type="button" className="secondary-button" disabled={locationPage >= locationPageCount} onClick={() => setLocationPage((page) => page + 1)}>Next</button>
          </div>
        </div>
      </Modal>}

      {modal && <Modal wide={modal === 'add' || modal === 'count'} title={{ add: 'Add store item', request: 'New consumable requisition', transfer: 'Issue a durable asset', receive: 'Receive stock', count: 'New stock count', location: 'Add store location' }[modal]} onClose={() => setModal('')}>
        {modal === 'add' && <form action="/inventory/add" method="post" onSubmit={(event) => { onSubmit(event).then((saved) => { if (saved) setModal(''); }); }} className="form-grid">
          <FormSection title="Item details" description="Name, category, and the unit used to issue stock">
            <label className="full">Item name<input name="name" maxLength="120" required /></label>
            <label>Category<select name="category" value={category} onChange={(event) => setCategory(event.target.value)}>{Object.keys(categories).map((name) => <option key={name}>{name}</option>)}</select></label>
            <label>Subcategory<select name="subcategory" key={category}>{(categories[category] || []).map((name) => <option key={name}>{name}</option>)}</select></label>
            <label>Unit of measure<input name="unit_of_measure" maxLength="30" defaultValue="Units" required /></label>
            <label>Item tracking<select name="is_consumable"><option value="true">Consumable</option><option value="false">Durable asset or tool</option></select></label>
          </FormSection>
          <FormSection title="Stock and purchasing" description="Opening balance, reorder point, and purchase unit">
            <label>Purchase unit<input name="purchase_unit" maxLength="30" defaultValue="Units" /></label>
            <label>Units per purchase unit<input name="units_per_purchase_unit" type="number" min="0.001" step="0.001" defaultValue="1" required /></label>
            <label>Opening quantity (base units)<input name="current_stock" type="number" min="0" step="0.001" defaultValue="0" required /></label>
            <label>Reorder level<input name="reorder_level" type="number" min="0" step="0.001" defaultValue="10" required /></label>
            <label className="full">Opening unit cost (optional)<input name="unit_cost" type="number" min="0.01" step="0.01" /></label>
            <label className="full">Guest billing price (optional)<input name="billing_price" type="number" min="0" step="0.01" placeholder="Price per unit when billed to a guest" /></label>
          </FormSection>
          <FormSection title="Supplier and location" description="Optional defaults used for reorder suggestions and stock movements">
            <label>Preferred supplier<select name="preferred_supplier_id" defaultValue=""><option value="">No preferred supplier</option>{(data.suppliers || []).filter((supplier) => supplier.is_active).map((supplier) => <option key={supplier.id} value={supplier.id}>{supplier.name}</option>)}</select></label>
            <label>Store location<select name="location_id" defaultValue={(data.locations || []).filter((location) => location.is_active)[0]?.id || ''}>{(data.locations || []).filter((location) => location.is_active).map((location) => <option key={location.id} value={location.id}>{location.name}</option>)}</select></label>
          </FormSection>
          <ModalActions onCancel={() => setModal('')} submitLabel="Add item" />
        </form>}
        {modal === 'location' && <form action="/inventory/locations/add" method="post" onSubmit={(event) => { onSubmit(event).then((saved) => { if (saved) setModal(''); }); }} className="form-grid">
          <label className="full">Location name<input name="name" maxLength="100" required placeholder="e.g. Main Store, Bar Store, Kitchen Store" /></label>
          <ModalActions onCancel={() => setModal('')} submitLabel="Add location" />
        </form>}
        {modal === 'request' && <form action="/store/request" method="post" onSubmit={(event) => { onSubmit(event).then((saved) => { if (saved) setModal(''); }); }} className="form-grid">
          <FormSection title="Request" description="Choose the item and quantity needed">
            <label className="full">Consumable item<select name="item_id" required><option value="">Select an item</option>{consumables.filter((item) => item.is_active).map((item) => <option key={item.id} value={item.id}>{item.name} ({item.current_stock} {item.unit_of_measure})</option>)}</select></label>
            <label>Quantity<input name="quantity" type="number" min="0.001" step="0.001" required /></label>
          </FormSection>
          <FormSection title="Delivery" description="Where the stock goes and who requested it">
            <label>Department<select name="department_id" required><option value="">Select department</option>{data.departments.map((dept) => <option key={dept.id} value={dept.id}>{dept.name}</option>)}</select></label>
            <label className="full">Requester name<input name="requester_name" maxLength="100" required /></label>
          </FormSection>
          <ModalActions onCancel={() => setModal('')} submitLabel="Submit request" />
        </form>}
        {modal === 'transfer' && <form action="/assets/transfer" method="post" onSubmit={(event) => { onSubmit(event).then((saved) => { if (saved) setModal(''); }); }} className="form-grid">
          <FormSection title="Asset" description="Choose the durable item and quantity to issue">
            <label className="full">Durable asset<select name="item_id" required><option value="">Select an item</option>{durable.filter((item) => item.is_active).map((item) => <option key={item.id} value={item.id}>{item.name} ({item.current_stock} {item.unit_of_measure} available)</option>)}</select></label>
            <label>Quantity<input name="quantity" type="number" min="1" step="0.001" required /></label>
          </FormSection>
          <FormSection title="Custody" description="Who takes the asset and which department owns it">
            <label>Department<select name="department_id" required><option value="">Select department</option>{data.departments.map((dept) => <option key={dept.id} value={dept.id}>{dept.name}</option>)}</select></label>
            <label className="full">Borrower or custodian<input name="borrower_name" maxLength="100" required /></label>
          </FormSection>
          <ModalActions onCancel={() => setModal('')} submitLabel="Issue asset" />
        </form>}
        {modal === 'receive' && <form action="/inventory/receive" method="post" onSubmit={(event) => { onSubmit(event).then((saved) => { if (saved) setModal(''); }); }} className="form-grid">
          <FormSection title="Receipt" description="Item, receiving store, and quantity received">
            <label className="full">Item<select name="item_id" required defaultValue={receiveItemId}><option value="">Select item</option>{data.items.map((item) => <option key={item.id} value={item.id}>{item.name} ({formatQty(item.current_stock)} on hand){item.location ? ` · ${item.location}` : ''}</option>)}</select></label>
            <label className="full">Receiving store<select name="location_id" required defaultValue={(data.locations || []).find((location) => location.is_active && location.name === 'Main Store')?.id || ''}><option value="">Select store</option>{(data.locations || []).filter((location) => location.is_active).map((location) => <option key={location.id} value={location.id}>{location.name}</option>)}</select></label>
            <label>Quantity received<input name="quantity" type="number" min="0.001" step="0.001" required /></label>
            <label>Quantity entered in<select name="quantity_uom" defaultValue="base"><option value="base">Base unit</option><option value="purchase">Purchase unit</option></select></label>
          </FormSection>
          <FormSection title="Cost and reference" description="Cost per base unit and the supplier document">
            <label className="full">Unit cost (KSh, per base unit)<input name="unit_cost" type="number" min="0.01" step="0.01" required /></label>
            <label className="full">Supplier, invoice, or GRN reference<input name="reference" maxLength="100" required /></label>
          </FormSection>
          <ModalActions onCancel={() => setModal('')} submitLabel="Save receipt" />
        </form>}
        {modal === 'count' && <form action="/inventory/stock-counts" method="post" onSubmit={(event) => { onSubmit(event).then((saved) => { if (saved) setModal(''); }); }} className="form-grid">
          <FormSection title="Counted items" description="Enter the physical quantity counted. Book quantities are captured at submission and a second administrator must approve before adjustment.">
            <div className="full count-lines">
              {countRows.map((rowKey) => <div key={rowKey} className="count-line-grid">
                <label>Item<select name="item_id[]" required defaultValue=""><option value="">Select item</option>{data.items.map((item) => <option key={item.id} value={item.id}>{item.name} (book: {item.current_stock} {item.unit_of_measure})</option>)}</select></label>
                <label>Physical quantity<input name="counted_quantity[]" type="number" min="0" step="0.001" required /></label>
                <label>Reason<select name="reason_code[]" defaultValue="COUNT_CORRECTION"><option value="COUNT_CORRECTION">Count correction</option><option value="DAMAGE">Damage</option><option value="THEFT">Theft or loss</option><option value="EXPIRY">Expiry</option><option value="OTHER">Other</option></select></label>
                <label>Line note<input name="line_note[]" maxLength={500} placeholder="Optional count note" /></label>
                {countRows.length > 1 && <button type="button" className="text-button danger-text" onClick={() => setCountRows((rows) => rows.filter((key) => key !== rowKey))}>Remove line</button>}
              </div>)}
            </div>
            <div className="full"><button type="button" className="secondary-button" onClick={() => { setCountRows((rows) => [...rows, countRowSeq]); setCountRowSeq((seq) => seq + 1); }}><Plus size={14} /> Add item line</button></div>
            <label className="full">Count notes / reference<input name="notes" maxLength={500} placeholder="e.g. Month-end count sheet MC-12" /></label>
          </FormSection>
          <ModalActions onCancel={() => setModal('')} submitLabel="Submit for approval" />
        </form>}
      </Modal>}

      {returnSupplierItem && <Modal title={`Return ${returnSupplierItem.name} to supplier`} description={`On hand: ${returnSupplierItem.current_stock} ${returnSupplierItem.unit_of_measure}`} onClose={() => setReturnSupplierItemId(null)}>
        <form action="/inventory/supplier-returns" method="post" onSubmit={(event) => { onSubmit(event).then((saved) => { if (saved) setReturnSupplierItemId(null); }); }} className="form-grid">
          <input type="hidden" name="item_id" value={returnSupplierItem.id} />
          <FormSection title="Supplier return" description="Stock leaves the store immediately and is recorded in the stock ledger.">
            <label>Quantity ({returnSupplierItem.unit_of_measure})<input name="quantity" type="number" min="0.001" max={returnSupplierItem.current_stock} step="0.001" required /></label>
            <label>Supplier<select name="supplier_id" defaultValue={returnSupplierItem.preferred_supplier_id || ''}><option value="">Unassigned supplier</option>{(data.suppliers || []).map((supplier) => <option key={supplier.id} value={supplier.id}>{supplier.name}</option>)}</select></label>
            <label className="full">Credit note / return reference<input name="credit_note_ref" maxLength={100} placeholder="Supplier credit note or return note number" /></label>
            <label className="full">Reason<input name="reason" maxLength={500} required placeholder="Why is the stock being returned?" /></label>
          </FormSection>
          <ModalActions onCancel={() => setReturnSupplierItemId(null)} submitLabel="Record supplier return" />
        </form>
      </Modal>}

      {rejectCount && <Modal title={`Reject stock count ${rejectCount.reference}`} onClose={() => setRejectCountId(null)}>
        <form action={`/inventory/stock-counts/${rejectCount.id}/reject`} method="post" onSubmit={(event) => { onSubmit(event).then((saved) => { if (saved) setRejectCountId(null); }); }} className="form-grid">
          <FormSection title="Reject count" description="No stock will be posted. The count can be resubmitted with corrected quantities.">
            <label className="full">Reason<input name="reason" maxLength={500} required placeholder="State why this count is being rejected" /></label>
          </FormSection>
          <ModalActions onCancel={() => setRejectCountId(null)} submitLabel="Reject stock count" destructive />
        </form>
      </Modal>}
    </section>
  );
}

function Modal({ title, children, onClose, wide = false, drawer = false, description = '' }) {
  const modalRef = useRef(null);
  const closeRef = useRef(onClose);
  closeRef.current = onClose;

  useEffect(() => {
    const previouslyFocused = document.activeElement;
    const node = modalRef.current;
    const focusable = () => [...node.querySelectorAll('button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])')]
      .filter((element) => element.offsetParent !== null || element === document.activeElement);
    const initial = node.querySelector('input:not([type="hidden"]), select, textarea') || focusable()[0];
    initial?.focus();

    const onKeyDown = (event) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        closeRef.current();
        return;
      }
      if (event.key !== 'Tab') return;
      const elements = focusable();
      if (!elements.length) return;
      const first = elements[0];
      const last = elements[elements.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    };
    document.addEventListener('keydown', onKeyDown, true);
    return () => {
      document.removeEventListener('keydown', onKeyDown, true);
      if (previouslyFocused instanceof HTMLElement) previouslyFocused.focus();
    };
  }, []);

  return <div className={`modal-backdrop ${drawer ? 'modal-backdrop-drawer' : ''}`} onMouseDown={(event) => { if (event.target === event.currentTarget) onClose(); }}>
    <section ref={modalRef} className={`modal ${wide ? 'modal-wide' : ''} ${drawer ? 'modal-drawer' : ''}`} role="dialog" aria-modal="true" aria-label={title}>
      <header><div><h2>{title}</h2>{description && <p>{description}</p>}</div><button className="icon-button" onClick={onClose} aria-label="Close"><X size={18} /></button></header>
      {children}
    </section>
  </div>;
}

function ConfirmDialog({ request, onResolve }) {
  return <Modal title={request.title} onClose={() => onResolve(false)}>
    <div className="confirm-body">
      {request.message && <p>{request.message}</p>}
      <div className="modal-actions">
        <button type="button" className="secondary-button" onClick={() => onResolve(false)}>Cancel</button>
        <button type="button" className={request.destructive ? 'danger-button' : 'primary-button'} onClick={() => onResolve(true)} autoFocus>{request.confirmLabel}</button>
      </div>
    </div>
  </Modal>;
}

function ModalActions({ onCancel, submitLabel = 'Save and continue', destructive = false }) {
  return <div className="modal-actions full"><button type="button" className="secondary-button" onClick={onCancel}>Cancel</button><button className={destructive ? 'danger-button' : 'primary-button'} type="submit">{submitLabel} <Check size={16} /></button></div>;
}

function Status({ value }) {
  const normal = (value || '').toUpperCase();
  const settled = ['PAID', 'SETTLED', 'SAVED', 'COMPLETED', 'CONFIRMED', 'RESOLVED', 'RESOLVED & PAID', 'FULLY RETURNED', 'ISSUED', 'IN', 'RETURNED_GOOD', 'APPROVED', 'IN_USE', 'IN_STORE', 'RECEIVED', 'MATCHED', 'FULLY_RETURNED'].includes(normal);
  const wrong = ['DAMAGED_LOST', 'REJECTED', 'DISPOSED', 'LOST', 'VARIANCE', 'VOID', 'OVERDUE', 'MISSING', 'AMOUNT_MISMATCH'].includes(normal);
  const inProgress = ['ACTIVE', 'OUT'].includes(normal);
  const color = settled ? 'green' : wrong ? 'red' : inProgress ? 'blue' : 'amber';
  const labels = {
    'Pending Approval': 'Awaiting approval',
    'Pending Purchase': 'Approved · awaiting payment',
    'Partially Paid': 'Partially paid',
    'NOT_REQUIRED': 'Receipt not required'
  };
  const label = labels[value] || (value || 'Unknown').replaceAll('_', ' ');
  return <span className={`status status-${color}`}>{label}</span>;
}

function EmptyRow({ columns, text, action }) {
  return <tr><td className="empty-row" colSpan={columns}>{text}{action && <div className="empty-row-action">{action}</div>}</td></tr>;
}

function ModalLogin({ onSubmit, error, bootstrapRequired }) {
  return <main className="login-page"><section className="login-card"><div className="login-brand"><img src="/static/gymkhana-logo.jpeg" alt="Thika Gymkhana Club" /></div><p className="eyebrow">THIKA GYMKHANA CLUB</p><h1>Welcome back</h1><p className="login-intro">Sign in to manage the club's store, staff, and accounts.</p>{bootstrapRequired ? <div className="setup-notice">No accounts exist yet. Set <code>INITIAL_ADMIN_PASSWORD</code> (and optionally <code>INITIAL_ADMIN_USERNAME</code>) in the environment, then restart the app to create the first administrator.</div> : error && <div className="alert alert-error">{error}</div>}<form onSubmit={onSubmit} className="login-form"><label>Username<input name="username" autoComplete="username" required autoFocus /></label><label>Password<input name="password" type="password" autoComplete="current-password" required /></label><button className="primary-button" type="submit">Sign in</button></form><small>Ask an administrator if you need access to another section.</small></section></main>;
}

const Login = ModalLogin;

function formatDate(value) {
  if (!value) return '—';
  return new Date(value).toLocaleDateString('en-GB', { day: '2-digit', month: 'short', year: 'numeric' });
}

createRoot(document.getElementById('root')).render(<App />);
