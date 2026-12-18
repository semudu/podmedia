/* =========================================================
   PodMedia v1.0 Clean Frontend Extension
   - Preserves exact 3/2/1-column Home layout
   - Enforces coupled dependencies (Plex vs Jellyfin ecosystems)
   - First-Run Onboarding Wizard ONLY on fresh installs
   ========================================================= */
(function () {
    let wizardStep = 1;
    let wizardAutoChecked = false;
    let cachedFeatures = null;
    let loadedMediaServer = 'plex';
    let loadedTraktAvailable = false;

    function isTr() {
        return (localStorage.getItem('podmedia_lang') || 'tr') === 'tr';
    }

    function el(id) {
        return document.getElementById(id);
    }

    function setDisplay(id, show, displayType) {
        const node = el(id);
        if (node) node.style.display = show ? (displayType || '') : 'none';
    }

    function syncDependentSettingsVisibility() {
        const ms = el('set-media-server')?.value || (cachedFeatures && cachedFeatures.media_server) || 'plex';
        const isJellyfin = (ms === 'jellyfin');
        const dlOn = el('set-enable-downloads') ? !!el('set-enable-downloads').checked : true;
        const musOn = el('set-enable-music') ? !!el('set-enable-music').checked : true;
        const bazOn = dlOn && (el('set-enable-bazarr') ? !!el('set-enable-bazarr').checked : false);

        // Coupled sub-module toggles inside Settings
        setDisplay('set-row-bazarr', dlOn, 'flex');
        setDisplay('set-row-vpn', dlOn, 'flex');
        // Jellyseerr is ONLY for Jellyfin + Downloads (Plex has native Watchlist + Trakt)
        setDisplay('set-row-jellyseerr', isJellyfin && dlOn, 'flex');

        // Hide Downloads / Music setting groups if disabled
        setDisplay('set-group-downloads-box', dlOn);
        setDisplay('set-bazarr-config-grid', dlOn && bazOn, 'grid');
        setDisplay('set-group-music-box', musOn);

        // Coupled Plex-only vs Jellyfin-only settings inside Network & Music groups
        const plexNetTitle = el('set-network-group-title');
        if (plexNetTitle) {
            plexNetTitle.innerText = isJellyfin
                ? (isTr() ? 'Jellyfin & Ağ' : 'Jellyfin & Network')
                : (isTr() ? 'Plex, Trakt & Ağ' : 'Plex, Trakt & Network');
        }
        setDisplay('set-field-plex-ip', !isJellyfin, 'flex');
        setDisplay('set-field-plex-host', !isJellyfin, 'flex');
        setDisplay('set-field-jellyfin-user', isJellyfin, 'flex');
        setDisplay('set-field-jellyfin-pass', isJellyfin, 'flex');
        setDisplay('trakt-threshold-field', !isJellyfin && loadedTraktAvailable, 'flex');
        setDisplay('trakt-ratings-field', !isJellyfin && loadedTraktAvailable, 'flex');
        setDisplay('trakt-watched-field', !isJellyfin && loadedTraktAvailable, 'flex');
        // Plexamp-specific rating/delete automation applies only to Plex ecosystem
        setDisplay('set-row-plexamp-dislike', !isJellyfin, 'flex');
        setDisplay('set-row-plexamp-ratings', !isJellyfin, 'flex');

        // Media server switch warning hint when user picks a different server than currently active
        const warnEl = el('set-ms-switch-note');
        if (warnEl) {
            if (ms !== loadedMediaServer) {
                warnEl.style.display = 'block';
                warnEl.innerText = isTr()
                    ? `⚠️ Kaydet dediğinizde ${loadedMediaServer.toUpperCase()} durdurulup ${ms.toUpperCase()} devreye alınacak. Film/dizi/müzik dosyalarınız korunur; izleme geçmişi her sunucuda ayrı tutulur.`
                    : `⚠️ Saving will stop ${loadedMediaServer.toUpperCase()} and switch to ${ms.toUpperCase()}. Media files stay intact; watch history is separate per server.`;
            } else {
                warnEl.style.display = 'none';
            }
        }
    }

    function applyCapabilities(data) {
        if (!data || !data.features) return;
        const f = data.features;
        const containers = data.containers || {};
        cachedFeatures = f;

        const isJellyfin = f.media_server === 'jellyfin';
        const playerPort = isJellyfin ? '8096' : '32400';
        const playerPath = isJellyfin ? '' : '/web';
        const playerContainer = isJellyfin ? 'media_center_jellyfin' : 'media_center_plex';
        const playerRunning = !!containers[playerContainer];

        // 1. Dynamic Home Mode Cards + exact column class (3, 2, or 1 columns — zero wrapping bugs)
        setDisplay('mode-card-downloads', !!f.enable_downloads);
        setDisplay('mode-card-music', !!f.enable_music);
        const visibleCount = 1 + (f.enable_downloads ? 1 : 0) + (f.enable_music ? 1 : 0);
        const grid = el('home-modes-grid');
        if (grid) {
            grid.classList.toggle('cols-2', visibleCount === 2);
            grid.classList.toggle('cols-1', visibleCount === 1);
        }

        const qLink = el('quick-plex-link');
        if (qLink) {
            qLink.setAttribute('data-port', playerPort);
            qLink.setAttribute('data-path', playerPath);
            qLink.innerText = isJellyfin
                ? (isTr() ? 'Jellyfin Aç ↗' : 'Open Jellyfin ↗')
                : (isTr() ? 'Oynatıcıyı Aç ↗' : 'Open Player ↗');
            if (typeof setLinkEnabled === 'function') setLinkEnabled('quick-plex-link', playerRunning);
        }
        const wlBtn = el('quick-watchlist-link');
        if (wlBtn) wlBtn.style.display = isJellyfin ? 'none' : '';

        const musicDesc = el('mode-music-desc');
        if (musicDesc) {
            musicDesc.innerText = isJellyfin
                ? (isTr()
                    ? 'Harici disk uyurken Finamp / Jellyfin ile dinle; Aurral & Slskd ile FLAC keşfet ve indir.'
                    : 'Listen via Finamp / Jellyfin with external disk asleep; discover & download FLAC via Aurral & Slskd.')
                : (isTr()
                    ? 'Harici disk uyurken Plexamp ile dinle, Aurral & Slskd ile FLAC müzik keşfet ve indir.'
                    : 'Listen via Plexamp with external disk asleep, discover & download FLAC via Aurral & Slskd.');
        }

        // Home Ecosystem rows (coupled cleanly to active server & modules)
        const showMusicEco = !!f.enable_music;
        const showTraktEco = !isJellyfin && (!!data.trakt_configured || !!f.enable_downloads);
        setDisplay('eco-music-row', showMusicEco, 'flex');
        setDisplay('eco-trakt-row', showTraktEco, 'flex');
        const ecoPanel = el('eco-trakt-row')?.parentElement;
        if (ecoPanel) ecoPanel.style.display = (showMusicEco || showTraktEco) ? '' : 'none';

        // 2. Dynamic Admin Service Rows & Groups
        setDisplay('svc-row-plex', !isJellyfin, 'flex');
        setDisplay('svc-row-plextraktsync', !isJellyfin, 'flex');
        setDisplay('svc-row-jellyfin', isJellyfin, 'flex');

        setDisplay('svc-group-downloads', !!f.enable_downloads);
        setDisplay('svc-row-bazarr', !!f.enable_bazarr, 'flex');
        setDisplay('svc-row-jellyseerr', !!f.enable_jellyseerr, 'flex');
        setDisplay('svc-row-gluetun', !!f.enable_vpn, 'flex');
        setDisplay('svc-group-music', !!f.enable_music);

        if (typeof updateServiceRow === 'function') {
            const jfStub = (containers.media_center_jellyfin && data.plex_disk_mode === 'stub')
                ? (isTr() ? 'Aktif (Müzik Modu · Disk Uykuda)' : 'Active (Music Mode · Disk Asleep)')
                : null;
            updateServiceRow('jellyfin', !!containers.media_center_jellyfin, jfStub);
            updateServiceRow('bazarr', !!containers.media_center_bazarr);
            updateServiceRow('jellyseerr', !!containers.media_center_jellyseerr);
            updateServiceRow('gluetun', !!containers.media_center_gluetun);
        }

        const cinemaList = isJellyfin
            ? [!!containers.media_center_jellyfin]
            : [!!containers.media_center_plex, !!containers.media_center_plextraktsync];
        const dlList = f.enable_downloads
            ? [
                !!containers.media_center_radarr,
                !!containers.media_center_sonarr,
                !!containers.media_center_qbittorrent,
                !!containers.media_center_prowlarr,
                !!containers.media_center_flaresolverr,
                ...(f.enable_bazarr ? [!!containers.media_center_bazarr] : []),
                ...(f.enable_jellyseerr ? [!!containers.media_center_jellyseerr] : []),
                ...(f.enable_vpn ? [!!containers.media_center_gluetun] : []),
            ]
            : [];
        const musicList = f.enable_music
            ? [!!containers.media_center_aurral, !!containers.media_center_slskd]
            : [];

        if (typeof updateGroupBadge === 'function') {
            updateGroupBadge('svc-group-plex-count', cinemaList);
            if (f.enable_downloads) updateGroupBadge('svc-group-downloads-count', dlList);
            if (f.enable_music) updateGroupBadge('svc-group-music-count', musicList);
        }

        const allEnabled = [...cinemaList, ...dlList, ...musicList];
        const runningEnabled = allEnabled.filter(Boolean).length;
        const tabCount = el('tab-services-count');
        if (tabCount) tabCount.innerText = `${runningEnabled}/${allEnabled.length}`;

        if (typeof updateDynamicServiceLinks === 'function') {
            updateDynamicServiceLinks();
        }

        const fSrv = el('footer-server-pill');
        if (fSrv) fSrv.innerText = isJellyfin ? 'Jellyfin' : 'Plex';
        const fRt = el('footer-runtime-pill');
        if (fRt && data.runtime && data.runtime.engine) {
            const eng = String(data.runtime.engine);
            fRt.innerText = eng.charAt(0).toUpperCase() + eng.slice(1);
        }

        // First-Run Onboarding Wizard: opens ONLY on fresh unconfigured installs
        if (!wizardAutoChecked) {
            wizardAutoChecked = true;
            if (f.onboarding_completed === false) {
                openWizard();
            }
        }
    }

    function renderLiveDownloadsStrip(hubData) {
        const strip = el('home-live-downloads');
        if (!strip) return;
        const feats = (hubData && hubData.features) || cachedFeatures || {};
        const dl = (hubData && hubData.downloads) || { active_count: 0, items: [] };
        if (!feats.enable_downloads || !dl.online || dl.active_count <= 0) {
            strip.style.display = 'none';
            return;
        }
        strip.style.display = 'flex';
        const activeItems = (dl.items || []).filter(i => i.is_active).slice(0, 3);
        const totalSpd = activeItems.reduce((acc, i) => acc + (i.speed_mbps || 0), 0).toFixed(1);
        const headTitle = el('home-live-dl-title');
        if (headTitle) {
            headTitle.innerHTML = `<svg class="ui-ico" viewBox="0 0 24 24"><path d="M12 3v12"/><path d="m7 10 5 5 5-5"/><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/></svg> ${dl.active_count} ${isTr() ? 'Aktif İndirme' : 'Active Download(s)'} <span class="badge on">${totalSpd} MB/s</span>`;
        }
        const rowsEl = el('home-live-dl-rows');
        if (rowsEl) {
            rowsEl.innerHTML = activeItems.map(it => {
                const safeName = String(it.name || '').replace(/[<>&"]/g, '');
                return `
                <div class="live-dl-mini-item">
                    <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:55%;">${safeName}</span>
                    <div class="live-dl-mini-bar"><div class="live-dl-mini-fill" style="width:${Math.min(100, it.progress || 0)}%"></div></div>
                    <span style="font-family:'JetBrains Mono',monospace;white-space:nowrap;">${it.progress}% · ${it.speed_mbps} MB/s</span>
                </div>`;
            }).join('');
        }
        if (typeof setLinkEnabled === 'function') {
            setLinkEnabled('home-dl-qbit-link', true);
        }
    }

    function populateSettingsForm(s) {
        if (!s) return;
        loadedMediaServer = s.media_server || 'plex';
        loadedTraktAvailable = !!s.trakt_available;
        if (el('set-media-server')) el('set-media-server').value = loadedMediaServer;
        if (el('set-runtime')) el('set-runtime').value = s.runtime || 'auto';
        if (el('set-enable-downloads')) el('set-enable-downloads').checked = !!s.enable_downloads;
        if (el('set-enable-music')) el('set-enable-music').checked = !!s.enable_music;
        if (el('set-enable-bazarr')) el('set-enable-bazarr').checked = !!s.enable_bazarr;
        if (el('set-enable-vpn')) el('set-enable-vpn').checked = !!s.enable_vpn;
        if (el('set-enable-jellyseerr')) el('set-enable-jellyseerr').checked = !!s.enable_jellyseerr;
        if (el('set-idle-exit')) el('set-idle-exit').checked = !!s.idle_exit;
        if (el('set-subtitle-languages')) el('set-subtitle-languages').value = s.subtitle_languages || 'tr,en';
        if (el('set-bazarr-os-user')) el('set-bazarr-os-user').value = s.bazarr_opensubtitles_user || '';
        if (el('set-bazarr-os-pass')) {
            el('set-bazarr-os-pass').value = '';
            el('set-bazarr-os-pass').placeholder = s.bazarr_opensubtitles_pass_set
                ? (isTr() ? '•••••••• (Kayıtlı — değiştirmek için yazın)' : '•••••••• (Saved — type to change)')
                : 'password';
        }
        if (el('set-bazarr-subdl-key')) {
            el('set-bazarr-subdl-key').value = '';
            el('set-bazarr-subdl-key').placeholder = s.bazarr_subdl_key_set
                ? (isTr() ? '✓ Kayıtlı (değiştirmek için yeni anahtar girin)' : '✓ Saved (enter new key to replace)')
                : 'subdl.com API key';
        }
        if (el('set-jellyfin-user')) el('set-jellyfin-user').value = s.jellyfin_username || 'admin';
        if (el('set-jellyfin-pass')) {
            el('set-jellyfin-pass').value = '';
            el('set-jellyfin-pass').placeholder = s.jellyfin_password_set
                ? (isTr() ? '•••••••• (Kayıtlı — değiştirmek için yazın)' : '•••••••• (Saved — type to change)')
                : 'podmedia';
        }
        syncDependentSettingsVisibility();
    }

    function collectSettingsPayload() {
        const ms = el('set-media-server')?.value || loadedMediaServer;
        const dlOn = !!el('set-enable-downloads')?.checked;
        return {
            media_server: ms,
            runtime: el('set-runtime')?.value || 'auto',
            enable_downloads: dlOn,
            enable_music: !!el('set-enable-music')?.checked,
            enable_bazarr: dlOn && !!el('set-enable-bazarr')?.checked,
            enable_vpn: dlOn && !!el('set-enable-vpn')?.checked,
            enable_jellyseerr: (ms === 'jellyfin') && dlOn && !!el('set-enable-jellyseerr')?.checked,
            idle_exit: !!el('set-idle-exit')?.checked,
            subtitle_languages: (el('set-subtitle-languages')?.value || 'tr,en').trim(),
            bazarr_opensubtitles_user: (el('set-bazarr-os-user')?.value || '').trim(),
            bazarr_opensubtitles_pass: (el('set-bazarr-os-pass')?.value || '').trim(),
            bazarr_subdl_key: (el('set-bazarr-subdl-key')?.value || '').trim(),
            jellyfin_username: (el('set-jellyfin-user')?.value || '').trim(),
            jellyfin_password: (el('set-jellyfin-pass')?.value || '').trim(),
        };
    }

    // ---- First-Run Onboarding Wizard (Coupled package choices, fresh installs only) ----
    function syncWizardDependencies() {
        const isJellyfin = !!el('wiz-card-jellyfin')?.classList.contains('selected');
        const dlOn = !!el('wiz-downloads')?.checked;
        setDisplay('wiz-jellyfin-creds', isJellyfin, 'flex');
        setDisplay('wiz-row-bazarr', dlOn, 'flex');
        setDisplay('wiz-row-vpn', dlOn, 'flex');
        setDisplay('wiz-row-jellyseerr', isJellyfin && dlOn, 'flex');
        const musDesc = el('wiz-music-desc');
        if (musDesc) {
            if (isTr()) {
                musDesc.innerText = isJellyfin
                    ? 'Finamp / Jellyfin + Aurral + Slskd (FLAC keşif & indirme)'
                    : 'Plexamp + Aurral + Slskd (FLAC keşif, puanlama & indirme)';
            } else {
                musDesc.innerText = isJellyfin
                    ? 'Finamp / Jellyfin + Aurral + Slskd (FLAC discovery & download)'
                    : 'Plexamp + Aurral + Slskd (FLAC discovery, ratings & download)';
            }
        }
    }

    function openWizard() {
        wizardStep = 1;
        setWizardMediaServer('jellyfin');
        if (el('wiz-downloads')) el('wiz-downloads').checked = true;
        if (el('wiz-bazarr')) el('wiz-bazarr').checked = false;
        if (el('wiz-vpn')) el('wiz-vpn').checked = false;
        if (el('wiz-jellyseerr')) el('wiz-jellyseerr').checked = false;
        if (el('wiz-music')) el('wiz-music').checked = false;
        if (el('wiz-idle-exit')) el('wiz-idle-exit').checked = false;
        syncWizardDependencies();
        renderWizardStep();
        el('onboarding-modal')?.classList.add('open');
    }

    function closeWizard() {
        el('onboarding-modal')?.classList.remove('open');
    }

    function setWizardMediaServer(ms) {
        el('wiz-card-jellyfin')?.classList.toggle('selected', ms === 'jellyfin');
        el('wiz-card-plex')?.classList.toggle('selected', ms === 'plex');
        syncWizardDependencies();
    }

    function renderWizardStep() {
        for (let i = 1; i <= 3; i++) {
            const pane = el(`wiz-step-${i}`);
            const dot = el(`wiz-dot-${i}`);
            if (pane) pane.style.display = (i === wizardStep) ? 'flex' : 'none';
            if (dot) dot.classList.toggle('active', i <= wizardStep);
        }
        if (el('wiz-back-btn')) el('wiz-back-btn').style.visibility = wizardStep > 1 ? 'visible' : 'hidden';
        if (el('wiz-next-btn')) el('wiz-next-btn').style.display = wizardStep < 3 ? 'inline-flex' : 'none';
        if (el('wiz-finish-btn')) el('wiz-finish-btn').style.display = wizardStep === 3 ? 'inline-flex' : 'none';
    }

    function wizardNext() {
        if (wizardStep < 3) {
            wizardStep++;
            syncWizardDependencies();
            renderWizardStep();
        }
    }

    function wizardBack() {
        if (wizardStep > 1) {
            wizardStep--;
            renderWizardStep();
        }
    }

    async function finishWizard() {
        const ms = el('wiz-card-jellyfin')?.classList.contains('selected') ? 'jellyfin' : 'plex';
        const dlOn = !!el('wiz-downloads')?.checked;
        const payload = {
            media_server: ms,
            enable_downloads: dlOn,
            enable_bazarr: dlOn && !!el('wiz-bazarr')?.checked,
            enable_vpn: dlOn && !!el('wiz-vpn')?.checked,
            enable_jellyseerr: (ms === 'jellyfin') && dlOn && !!el('wiz-jellyseerr')?.checked,
            enable_music: !!el('wiz-music')?.checked,
            idle_exit: !!el('wiz-idle-exit')?.checked,
            jellyfin_username: (el('wiz-jf-user')?.value || 'admin').trim(),
            jellyfin_password: (el('wiz-jf-pass')?.value || 'podmedia').trim(),
        };
        const btn = el('wiz-finish-btn');
        if (btn) btn.disabled = true;
        try {
            await fetch('/api/onboarding/complete', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload),
            });
            closeWizard();
            if (typeof fetchStatus === 'function') fetchStatus();
            if (typeof fetchHubSummary === 'function') fetchHubSummary(true);
        } finally {
            if (btn) btn.disabled = false;
        }
    }

    window.PodMediaV1 = {
        onStatus: applyCapabilities,
        onHubSummary: renderLiveDownloadsStrip,
        populateSettingsForm,
        collectSettingsPayload,
        syncDependentSettingsVisibility,
        syncWizardDependencies,
        openWizard,
        closeWizard,
        setWizardMediaServer,
        wizardNext,
        wizardBack,
        finishWizard,
    };
})();
