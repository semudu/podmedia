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
    let cachedImages = null;
    let cachedCatalogMeta = null;
    let cachedAppUpdate = null;
    let cachedMaintenanceStatus = null;
    let cachedTraktConfigured = false;
    let loadedMediaServer = 'plex';
    let loadedTraktAvailable = false;

    const SERVICE_LABELS = {
        plex: 'Plex',
        jellyfin: 'Jellyfin',
        plextraktsync: 'PlexTraktSync',
        radarr: 'Radarr',
        sonarr: 'Sonarr',
        qbittorrent: 'qBittorrent',
        prowlarr: 'Prowlarr',
        flaresolverr: 'FlareSolverr',
        bazarr: 'Bazarr',
        jellyseerr: 'Jellyseerr',
        gluetun: 'Gluetun (VPN)',
        aurral: 'Aurral',
        slskd: 'Slskd',
    };

    function shortTagLabel(tag) {
        const t = String(tag || '').trim();
        if (!t) return '';
        if (t.startsWith('version-')) {
            return t.slice('version-'.length).split('ubu')[0];
        }
        return t.length > 16 ? (t.slice(0, 14) + '…') : t;
    }

    function isServiceEnabledInUI(svc) {
        const f = cachedFeatures || {};
        const isJf = f.media_server === 'jellyfin';
        if (svc === 'plex') return !isJf;
        if (svc === 'jellyfin') return isJf;
        if (svc === 'plextraktsync') return !isJf && cachedTraktConfigured;
        if (svc === 'bazarr') return !!f.enable_bazarr;
        if (svc === 'jellyseerr') return !!f.enable_jellyseerr;
        if (svc === 'gluetun') return !!f.enable_vpn;
        if (['radarr', 'sonarr', 'prowlarr', 'qbittorrent', 'flaresolverr'].includes(svc)) {
            return !!f.enable_downloads;
        }
        if (['aurral', 'slskd'].includes(svc)) {
            return !!f.enable_music;
        }
        return true;
    }

    function updateCombinedUpdateBadges() {
        const images = cachedImages || {};
        const tr = isTr();
        const containerAvail = Object.keys(images).filter(s => images[s] && images[s].update_available && isServiceEnabledInUI(s)).length;
        const appAvail = (cachedAppUpdate && cachedAppUpdate.update_available) ? 1 : 0;
        const totalAvail = containerAvail + appAvail;

        const topBtn = el('admin-updates-btn');
        if (topBtn) {
            if (totalAvail > 0) {
                topBtn.style.display = 'inline-flex';
                topBtn.innerText = tr
                    ? `↑ ${totalAvail} Güncelleme`
                    : `↑ ${totalAvail} Update${totalAvail > 1 ? 's' : ''}`;
            } else {
                topBtn.style.display = 'none';
            }
        }

        const sumBadge = el('updates-summary-badge');
        if (sumBadge) {
            if (totalAvail > 0) {
                sumBadge.className = 'badge on';
                sumBadge.innerText = tr
                    ? `↑ ${totalAvail} Güncelleme`
                    : `↑ ${totalAvail} Update${totalAvail > 1 ? 's' : ''}`;
            } else {
                sumBadge.className = 'badge off';
                sumBadge.innerText = tr ? '✓ Güncel' : '✓ Up to Date';
            }
        }
    }

    function renderUpdatesVersionsList() {
        const listEl = el('updates-versions-list');
        const metaEl = el('verified-catalog-meta');
        const updAllBtn = el('btn-update-all-containers');
        const images = cachedImages;
        const tr = isTr();
        const availCount = images
            ? Object.keys(images).filter(s => images[s] && images[s].update_available && isServiceEnabledInUI(s)).length
            : 0;

        if (metaEl) {
            const datePart = (cachedCatalogMeta && cachedCatalogMeta.updated_at) ? ` · ${cachedCatalogMeta.updated_at}` : '';
            if (availCount > 0) {
                metaEl.innerText = tr
                    ? `${availCount} doğrulanmış konteyner güncellemesi mevcut${datePart}`
                    : `${availCount} verified container update(s) available${datePart}`;
                metaEl.style.color = 'var(--accent)';
            } else {
                metaEl.innerText = tr
                    ? `✓ Tüm etkin konteynerler güncel${datePart}`
                    : `✓ All active containers up to date${datePart}`;
                metaEl.style.color = '';
            }
        }

        if (updAllBtn) {
            updAllBtn.style.display = availCount > 0 ? 'inline-flex' : 'none';
        }

        if (!listEl) return;
        if (!images) {
            listEl.innerHTML = '';
            return;
        }

        listEl.innerHTML = '';
        Object.keys(images).forEach(svc => {
            if (!isServiceEnabledInUI(svc)) return;
            const info = images[svc] || {};
            const activeTag = info.running_tag || info.active_tag || info.pinned_tag || '';
            const pinnedTag = info.pinned_tag || '';
            const verifiedTag = info.verified_tag || pinnedTag;

            const row = document.createElement('div');
            row.className = 'ver-mgmt-row';

            const left = document.createElement('div');
            left.className = 'ver-mgmt-left';

            const nameEl = document.createElement('span');
            nameEl.className = 'ver-mgmt-name';
            nameEl.innerText = SERVICE_LABELS[svc] || svc;
            left.appendChild(nameEl);

            const curVerEl = document.createElement('span');
            curVerEl.className = 'svc-ver-text';
            curVerEl.title = `${info.repo || ''}:${activeTag}`;
            curVerEl.innerText = shortTagLabel(activeTag);
            left.appendChild(curVerEl);

            if (info.update_available) {
                const arrow = document.createElement('span');
                arrow.className = 'ver-arrow';
                arrow.innerText = `→ ${shortTagLabel(verifiedTag)}`;
                left.appendChild(arrow);
            }

            const actions = document.createElement('div');
            actions.className = 'ver-mgmt-actions';

            if (info.update_available) {
                const upBtn = document.createElement('button');
                upBtn.type = 'button';
                upBtn.className = 'btn btn-sm btn-ver btn-ver-update';
                upBtn.innerText = tr ? '↑ Güncelle' : '↑ Update';
                upBtn.title = tr
                    ? `Doğrulanmış sürüme güncelle (${verifiedTag})`
                    : `Update to verified release (${verifiedTag})`;
                upBtn.onclick = () => updateServiceImage(svc);
                actions.appendChild(upBtn);
            }

            if (info.can_rollback) {
                const rbTarget = (info.previous_tag && info.previous_tag !== info.active_tag)
                    ? info.previous_tag
                    : pinnedTag;
                const rbBtn = document.createElement('button');
                rbBtn.type = 'button';
                rbBtn.className = 'btn btn-sm btn-ver btn-ver-rollback';
                rbBtn.innerText = `↺ ${shortTagLabel(rbTarget)}`;
                rbBtn.title = tr
                    ? `${rbTarget} sürümüne geri dön`
                    : `Revert to ${rbTarget}`;
                rbBtn.onclick = () => rollbackServiceImage(svc);
                actions.appendChild(rbBtn);
            }

            row.appendChild(left);
            row.appendChild(actions);
            listEl.appendChild(row);
        });
    }

    function renderImageBadges() {
        const images = cachedImages;
        if (!images) return;
        const tr = isTr();

        Object.keys(images).forEach(svc => {
            const dot = el('dot-app-' + svc);
            const row = dot && dot.closest ? dot.closest('.service-row') : null;
            const right = row ? row.querySelector('.svc-right') : null;
            if (!right) return;

            const info = images[svc] || {};
            const hasUpd = !!info.update_available;
            let wrap = right.querySelector('.svc-ver-wrap');
            if (!hasUpd) {
                if (wrap) wrap.remove();
                return;
            }
            if (!wrap) {
                wrap = document.createElement('span');
                wrap.className = 'svc-ver-wrap';
                right.insertBefore(wrap, right.firstChild);
            }
            wrap.innerHTML = '';

            const curTag = info.running_tag || info.active_tag || info.pinned_tag || '';
            const verTag = info.verified_tag || '';
            const upBtn = document.createElement('button');
            upBtn.type = 'button';
            upBtn.className = 'btn btn-sm btn-ver btn-ver-update';
            upBtn.innerText = tr ? '↑ Güncelle' : '↑ Update';
            upBtn.title = tr
                ? `Yeni doğrulanmış sürüm: ${curTag} → ${verTag}`
                : `New verified release: ${curTag} → ${verTag}`;
            upBtn.onclick = () => updateServiceImage(svc);
            wrap.appendChild(upBtn);
        });

        updateCombinedUpdateBadges();
        renderUpdatesVersionsList();
    }

    function renderAppUpdateUI() {
        const d = cachedAppUpdate;
        const tr = isTr();
        const curEl = el('app-update-current');
        const stEl = el('app-update-status');
        const notesEl = el('app-update-notes');
        const updBtn = el('btn-update-app');
        const relLink = el('link-app-release');

        if (!d) {
            updateCombinedUpdateBadges();
            return;
        }

        const commitSuffix = d.local_commit ? ` (${d.local_commit})` : '';
        if (curEl) curEl.innerText = `v${d.current_version || '1.0.0'}${commitSuffix}`;

        if (stEl) {
            if (d.update_available) {
                const detail = d.commits_behind > 0 && d.latest_version === d.current_version
                    ? (tr ? `${d.commits_behind} yeni güncelleme hazır` : `${d.commits_behind} new update(s) ready`)
                    : (tr ? `Yeni sürüm hazır: v${d.latest_version}` : `New version ready: v${d.latest_version}`);
                stEl.innerText = `↑ ${detail}`;
                stEl.style.color = 'var(--accent)';
            } else if (d.error) {
                stEl.innerText = tr ? 'Çevrimdışı (son kontrol başarısız)' : 'Offline (update check skipped)';
                stEl.style.color = '';
            } else {
                stEl.innerText = tr ? '✓ Uygulama güncel' : '✓ App up to date';
                stEl.style.color = '';
            }
        }

        if (updBtn) {
            updBtn.style.display = (d.update_available && d.can_self_update) ? 'inline-flex' : 'none';
        }
        if (relLink) {
            if (d.update_available && !d.can_self_update && d.release_url) {
                relLink.href = d.release_url;
                relLink.style.display = 'inline-flex';
            } else {
                relLink.style.display = 'none';
            }
        }
        if (notesEl) {
            if (d.update_available && d.release_notes) {
                notesEl.innerText = d.release_notes;
                notesEl.style.display = 'block';
            } else {
                notesEl.style.display = 'none';
            }
        }

        updateCombinedUpdateBadges();
    }

    async function fetchAppUpdateStatus(opts) {
        const force = !!(opts && opts.force);
        const url = '/api/app/update/status' + (force ? '?force=1' : '');
        try {
            const res = await fetch(url);
            const data = await res.json();
            if (data && data.current_version) {
                cachedAppUpdate = data;
                renderAppUpdateUI();
            }
        } catch (e) {}
    }

    async function fetchImageStatus(opts) {
        const checkRemote = !!(opts && opts.checkRemote);
        const force = !!(opts && opts.force);
        const qs = [];
        if (checkRemote) qs.push('check_remote=1');
        if (force) qs.push('force=1');
        const url = '/api/images/status' + (qs.length ? '?' + qs.join('&') : '');
        try {
            const res = await fetch(url);
            const data = await res.json();
            if (data && data.images) {
                cachedImages = data.images;
                cachedCatalogMeta = {
                    updated_at: data.catalog_updated_at || '',
                    last_checked_ts: data.last_checked_ts || 0,
                    available_updates: data.available_updates || [],
                };
                renderImageBadges();
            }
        } catch (e) {}
    }

    async function checkAllUpdatesNow() {
        const btn = el('btn-check-all-updates');
        const tr = isTr();
        if (btn) {
            btn.disabled = true;
            btn.innerText = tr ? 'Kontrol ediliyor...' : 'Checking...';
        }
        try {
            await Promise.all([
                fetchAppUpdateStatus({ force: true }),
                fetchImageStatus({ checkRemote: true, force: true }),
            ]);
            const avail = (cachedCatalogMeta && cachedCatalogMeta.available_updates) || [];
            const enabledAvail = avail.filter(isServiceEnabledInUI).length;
            const appUpd = (cachedAppUpdate && cachedAppUpdate.update_available) ? 1 : 0;
            const totalFound = enabledAvail + appUpd;
            if (btn) {
                btn.innerText = totalFound > 0
                    ? (tr ? `↑ ${totalFound} güncelleme bulundu` : `↑ ${totalFound} update(s) found`)
                    : (tr ? '✓ Her şey güncel' : '✓ Everything Up to Date');
            }
        } finally {
            setTimeout(() => {
                if (btn) {
                    btn.disabled = false;
                    btn.innerText = isTr() ? 'Güncellemeleri Kontrol Et' : 'Check for Updates';
                }
            }, 3500);
        }
    }

    function updatePodMediaApp() {
        const d = cachedAppUpdate || {};
        const targetVer = d.latest_version || '';
        const msg = isTr()
            ? `PodMedia uygulamasını${targetVer ? ' (v' + targetVer + ')' : ''} güncellemek istiyor musunuz?\n\nÇalışan medya konteynerleriniz durdurulmaz; yalnızca web kontrol paneli kısa süreli yeniden başlatılır.`
            : `Update PodMedia${targetVer ? ' (to v' + targetVer + ')' : ''}?\n\nRunning media containers stay untouched; only the web dashboard briefly restarts.`;
        if (!confirm(msg)) return;
        if (typeof triggerAction === 'function') triggerAction('update-app', '');
    }

    function openUpdatesPanel() {
        if (typeof switchView === 'function') switchView('admin');
        const panel = el('admin-updates-panel');
        if (panel) {
            panel.open = true;
            setTimeout(() => panel.scrollIntoView({ behavior: 'smooth', block: 'start' }), 40);
        }
        refreshUpdatesPanel();
    }

    function refreshUpdatesPanel() {
        fetchAppUpdateStatus();
        fetchImageStatus();
    }

    function updateServiceImage(svc) {
        const info = (cachedImages && cachedImages[svc]) || {};
        const targetVer = info.verified_tag || info.pinned_tag || '';
        const msg = isTr()
            ? `'${svc.toUpperCase()}' servisini PodMedia tarafından test edilip doğrulanmış '${targetVer}' sürümüne güncellemek istiyor musunuz?\n\nDiğer servislere dokunulmaz. Sorun olursa Güncellemeler bölümünden tek tıkla önceki sürüme dönebilirsiniz.`
            : `Update '${svc.toUpperCase()}' to PodMedia's tested & verified '${targetVer}' release?\n\nOther services stay untouched. Rollback remains available under Updates.`;
        if (!confirm(msg)) return;
        if (typeof triggerAction === 'function') triggerAction('update-image', svc);
    }

    function updateAllAvailableImages() {
        const msg = isTr()
            ? `Doğrulanmış güncellemesi bulunan tüm aktif servisleri yeni kararlı sürümlere güncellemek istiyor musunuz?\n\nGerekirse her servis için tekil geri alma seçeneği Güncellemeler bölümünde korunur.`
            : `Update all enabled services with pending verified releases?\n\nPer-service rollback remains available inside the Updates section.`;
        if (!confirm(msg)) return;
        if (typeof triggerAction === 'function') triggerAction('update-all-images', '');
    }

    function rollbackServiceImage(svc) {
        const info = (cachedImages && cachedImages[svc]) || {};
        const rbTarget = (info.previous_tag && info.previous_tag !== info.active_tag)
            ? info.previous_tag
            : (info.pinned_tag || '');
        const msg = isTr()
            ? `'${svc.toUpperCase()}' servisini '${rbTarget}' sürümüne geri almak istiyor musunuz?`
            : `Roll '${svc.toUpperCase()}' back to '${rbTarget}'?`;
        if (!confirm(msg)) return;
        if (typeof triggerAction === 'function') triggerAction('rollback-image', svc);
    }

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
        const mvAct = el('set-watched-movie-action')?.value || 'keep';
        const tvStrat = el('set-tv-download-strategy')?.value || 'first_season_progressive';
        const showTrakt = !isJellyfin && loadedTraktAvailable;

        // Coupled sub-module toggles inside Advanced Settings
        setDisplay('set-row-bazarr', dlOn, 'flex');
        setDisplay('set-row-vpn', dlOn, 'flex');
        // Jellyseerr is ONLY for Jellyfin + Downloads (Plex has native Watchlist + Trakt)
        setDisplay('set-row-jellyseerr', isJellyfin && dlOn, 'flex');

        // Basic Settings group & conditional fields
        setDisplay('set-group-downloads-box', dlOn);
        setDisplay('set-field-movie-keep-rating', dlOn && mvAct !== 'keep', 'flex');
        setDisplay('set-field-tv-prefetch-buffer', dlOn && tvStrat === 'pilot_progressive', 'flex');
        const bazTransMode = el('set-bazarr-translator-mode')?.value || 'off';
        setDisplay('set-bazarr-prefs-box', dlOn && bazOn);
        setDisplay('set-field-bazarr-translator-source', dlOn && bazOn && bazTransMode !== 'off', 'flex');
        setDisplay('set-field-bazarr-gemini-key', dlOn && bazOn && bazTransMode === 'gemini', 'flex');
        setDisplay('set-field-bazarr-gemini-model', dlOn && bazOn && bazTransMode === 'gemini', 'flex');
        setDisplay('set-field-bazarr-gemini-tier', dlOn && bazOn && bazTransMode === 'gemini', 'flex');
        setDisplay('set-field-bazarr-openai-url', dlOn && bazOn && bazTransMode === 'openai_compatible', 'flex');
        setDisplay('set-field-bazarr-openai-model', dlOn && bazOn && bazTransMode === 'openai_compatible', 'flex');
        setDisplay('set-field-bazarr-openai-key', dlOn && bazOn && bazTransMode === 'openai_compatible', 'flex');
        setDisplay('set-group-music-box', musOn);
        setDisplay('set-field-dl-limit', dlOn, 'flex');
        setDisplay('set-field-up-limit', dlOn, 'flex');

        // Advanced Settings conditional fields & integrations
        setDisplay('set-field-plex-ip', !isJellyfin, 'flex');
        setDisplay('set-field-plex-host', !isJellyfin, 'flex');
        setDisplay('set-field-jellyfin-user', isJellyfin, 'flex');
        setDisplay('set-field-jellyfin-pass', isJellyfin, 'flex');
        setDisplay('set-field-sync-minutes', dlOn, 'flex');
        setDisplay('set-field-auto-rename', dlOn, 'flex');

        setDisplay('set-trakt-adv-grid', showTrakt, 'grid');
        setDisplay('trakt-threshold-field', showTrakt, 'flex');
        setDisplay('trakt-ratings-field', showTrakt, 'flex');
        setDisplay('trakt-watched-field', showTrakt, 'flex');
        setDisplay('set-bazarr-creds-grid', dlOn && bazOn, 'grid');
        setDisplay('set-music-adv-grid', musOn, 'grid');
        setDisplay('set-group-integrations-box', showTrakt || (dlOn && bazOn) || musOn);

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
        cachedTraktConfigured = !!data.trakt_configured;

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
        setDisplay('admin-maintenance-panel', !!(f.enable_downloads || f.enable_music));
        setDisplay('maint-row-watched', !!f.enable_downloads, 'flex');
        setDisplay('maint-row-watchlist', !!f.enable_downloads, 'flex');
        setDisplay('maint-row-bazarr', !!(f.enable_downloads && f.enable_bazarr), 'flex');
        setDisplay('maint-row-music-cleanup', !!f.enable_music, 'flex');
        setDisplay('maint-row-music-discovery', !!f.enable_music, 'flex');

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
            fetchImageStatus();
            fetchAppUpdateStatus();
        } else if (cachedImages) {
            renderImageBadges();
        } else if (el('view-admin')?.classList.contains('active')) {
            fetchImageStatus();
            fetchAppUpdateStatus();
            if (!cachedMaintenanceStatus) fetchMaintenanceStatus();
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
                const pct = Math.max(0, Math.min(100, Number(it.progress || 0)));
                const spd = Math.max(0, Number(it.speed_mbps || 0));
                return `
                <div class="live-dl-mini-item">
                    <span class="live-dl-mini-title" title="${safeName}">${safeName}</span>
                    <div class="live-dl-mini-bar"><div class="live-dl-mini-fill" style="width:${pct}%"></div></div>
                    <span class="live-dl-mini-meta">${pct.toFixed(1)}% · ${spd.toFixed(2)} MB/s</span>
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
        if (el('set-movie-quality-preset')) el('set-movie-quality-preset').value = s.movie_quality_preset || 'balanced_1080p';
        if (el('set-tv-quality-preset')) el('set-tv-quality-preset').value = s.tv_quality_preset || 'balanced_1080p';
        if (el('set-stalled-torrent-hours')) el('set-stalled-torrent-hours').value = String(s.stalled_torrent_hours ?? 3);
        if (el('apply-quality-existing-msg')) {
            el('apply-quality-existing-msg').innerText = '';
            el('apply-quality-existing-msg').style.color = '';
        }
        if (el('set-bazarr-archive-schedule')) el('set-bazarr-archive-schedule').value = s.bazarr_archive_schedule || 'weekly';
        if (el('set-bazarr-translator-mode')) el('set-bazarr-translator-mode').value = s.bazarr_translator_mode || 'off';
        if (el('set-bazarr-translator-source')) el('set-bazarr-translator-source').value = s.bazarr_translator_source_lang || 'en';
        if (el('set-bazarr-gemini-key')) {
            el('set-bazarr-gemini-key').value = '';
            const kCnt = Number(s.bazarr_gemini_key_count || (s.bazarr_gemini_key_set ? 1 : 0));
            el('set-bazarr-gemini-key').placeholder = s.bazarr_gemini_key_set
                ? (isTr()
                    ? `✓ Kayıtlı (${kCnt} anahtar — değiştirmek için yeni anahtar(lar) girin)`
                    : `✓ Saved (${kCnt} key(s) — enter new comma-separated keys to replace)`)
                : (isTr()
                    ? 'AIza... (farklı projelerden anahtarları virgülle ayırın)'
                    : 'AIza... (comma-separated across distinct projects)');
        }
        if (el('set-bazarr-gemini-model')) el('set-bazarr-gemini-model').value = s.bazarr_gemini_model || 'gemini-flash-lite-latest';
        if (el('set-bazarr-gemini-tier')) el('set-bazarr-gemini-tier').value = s.bazarr_gemini_tier || 'free';
        if (el('set-bazarr-openai-url')) el('set-bazarr-openai-url').value = s.bazarr_openai_base_url || '';
        if (el('set-bazarr-openai-model')) el('set-bazarr-openai-model').value = s.bazarr_openai_model || '';
        if (el('set-bazarr-openai-key')) {
            el('set-bazarr-openai-key').value = '';
            el('set-bazarr-openai-key').placeholder = s.bazarr_openai_key_set
                ? (isTr() ? '✓ Kayıtlı (değiştirmek için yeni anahtar girin)' : '✓ Saved (enter new key to replace)')
                : 'sk-...';
        }
        fetchBazarrArchiveStatus();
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
            movie_quality_preset: (el('set-movie-quality-preset')?.value || 'balanced_1080p').trim(),
            tv_quality_preset: (el('set-tv-quality-preset')?.value || 'balanced_1080p').trim(),
            stalled_torrent_hours: parseInt(el('set-stalled-torrent-hours')?.value ?? '3', 10),
            bazarr_archive_schedule: (el('set-bazarr-archive-schedule')?.value || 'weekly').trim(),
            bazarr_translator_mode: (el('set-bazarr-translator-mode')?.value || 'off').trim(),
            bazarr_translator_source_lang: (el('set-bazarr-translator-source')?.value || 'en').trim(),
            bazarr_gemini_api_key: (el('set-bazarr-gemini-key')?.value || '').trim(),
            bazarr_gemini_model: (el('set-bazarr-gemini-model')?.value || 'gemini-flash-lite-latest').trim(),
            bazarr_gemini_tier: (el('set-bazarr-gemini-tier')?.value || 'free').trim(),
            bazarr_openai_base_url: (el('set-bazarr-openai-url')?.value || '').trim(),
            bazarr_openai_model: (el('set-bazarr-openai-model')?.value || '').trim(),
            bazarr_openai_api_key: (el('set-bazarr-openai-key')?.value || '').trim(),
            bazarr_opensubtitles_user: (el('set-bazarr-os-user')?.value || '').trim(),
            bazarr_opensubtitles_pass: (el('set-bazarr-os-pass')?.value || '').trim(),
            bazarr_subdl_key: (el('set-bazarr-subdl-key')?.value || '').trim(),
            jellyfin_username: (el('set-jellyfin-user')?.value || '').trim(),
            jellyfin_password: (el('set-jellyfin-pass')?.value || '').trim(),
        };
    }

    function _formatMaintTimestamp(ts, tr) {
        const n = Number(ts || 0);
        if (n <= 0) return '';
        try {
            return new Date(n * 1000).toLocaleString(tr ? 'tr-TR' : 'en-US', {
                month: 'short',
                day: 'numeric',
                hour: '2-digit',
                minute: '2-digit',
            });
        } catch (e) {
            return '';
        }
    }

    function _renderTaskRunMeta(nodeId, runObj, prefixText) {
        const node = el(nodeId);
        if (!node) return;
        const tr = isTr();
        const parts = [];
        if (prefixText) parts.push(prefixText);
        if (runObj && Number(runObj.last_run_ts || 0) > 0) {
            const dt = _formatMaintTimestamp(runObj.last_run_ts, tr);
            const prefix = tr ? `Son işlem: ${dt}` : `Last run: ${dt}`;
            parts.push(runObj.last_summary ? `${prefix} · ${runObj.last_summary}` : prefix);
        } else {
            parts.push(tr ? 'Henüz çalıştırılmadı' : 'Not run yet');
        }
        node.innerText = parts.join(' | ');
        node.style.color = (runObj && runObj.last_status === 'error') ? 'var(--red)' : '';
    }

    function renderMaintenanceStatus() {
        const d = cachedMaintenanceStatus;
        if (!d || d.status !== 'ok') return;
        const tr = isTr();
        const runs = d.last_runs || {};

        const moviePolicyTr = {
            keep: 'Korunuyor',
            delete_after_rating: 'Puan sonrası sil',
            delete_after_24h: '24s sonra sil',
            delete_immediate: 'İzleme sonrası sil',
        };
        const moviePolicyEn = {
            keep: 'Keep',
            delete_after_rating: 'After rating',
            delete_after_24h: 'After 24h',
            delete_immediate: 'Immediate',
        };
        const tvPolicyTr = {
            keep: 'Korunuyor',
            delete_season_after_rating: 'Sezon + puan sonrası',
            delete_episode_after_24h: 'Bölüm 24s sonra',
            delete_episode_immediate: 'Bölüm hemen',
        };
        const tvPolicyEn = {
            keep: 'Keep',
            delete_season_after_rating: 'Season after rating',
            delete_episode_after_24h: 'Episode after 24h',
            delete_episode_immediate: 'Episode immediate',
        };
        const mPol = d.watched_movie_action || d.watched_media_action || 'keep';
        const tPol = d.watched_tv_action || 'keep';
        const keepMin = Number(d.movie_keep_min_rating ?? 10);
        const starMap = { 10: '5★', 9: '4.5★+', 8: '4★+' };
        const favNote = (mPol !== 'keep' && keepMin > 0 && starMap[keepMin])
            ? (tr ? ` (★${starMap[keepMin]} hariç)` : ` (${starMap[keepMin]} kept)`)
            : '';
        const polText = tr
            ? `Film: ${moviePolicyTr[mPol] || mPol}${favNote} · Dizi: ${tvPolicyTr[tPol] || tPol}`
            : `Movies: ${moviePolicyEn[mPol] || mPol}${favNote} · TV: ${tvPolicyEn[tPol] || tPol}`;
        _renderTaskRunMeta('maint-meta-watched', runs.watched_cleanup, polText);

        const bzEl = el('bazarr-archive-meta');
        const bz = d.bazarr_archive || {};
        const bzScanBtn = el('btn-bazarr-archive-scan');
        if (bzScanBtn) {
            bzScanBtn.disabled = !!bz.running;
        }
        if (bzEl) {
            if (bz.running) {
                bzEl.innerText = tr ? 'Arşiv taraması sürüyor...' : 'Archive scan running...';
                bzEl.style.color = 'var(--accent)';
            } else if (Number(bz.last_run_ts || 0) > 0) {
                const dt = _formatMaintTimestamp(bz.last_run_ts, tr);
                const base = tr ? `Son bakım: ${dt}` : `Last scan: ${dt}`;
                bzEl.innerText = bz.last_summary ? `${base} · ${bz.last_summary}` : base;
                bzEl.style.color = (bz.last_status === 'error') ? 'var(--red)' : '';
            } else {
                bzEl.innerText = tr ? 'Henüz arşiv bakımı yapılmadı' : 'Not scanned yet';
                bzEl.style.color = '';
            }
        }

        const excl = d.exclusions || {};
        const mCnt = Number(excl.movies || 0);
        const sCnt = Number(excl.series || 0);
        const exclText = tr
            ? `Hariç tutulan: ${mCnt} film, ${sCnt} dizi`
            : `Exclusions: ${mCnt} movies, ${sCnt} series`;
        _renderTaskRunMeta('maint-meta-watchlist', runs.watchlist_sync, exclText);
        _renderTaskRunMeta('maint-meta-music-cleanup', runs.music_cleanup, '');
        _renderTaskRunMeta('maint-meta-music-discovery', runs.music_discovery, '');
    }

    async function fetchMaintenanceStatus() {
        try {
            const res = await fetch('/api/maintenance/status');
            const d = await res.json();
            if (!d || d.status !== 'ok') return;
            cachedMaintenanceStatus = d;
            renderMaintenanceStatus();
        } catch (e) {}
    }

    async function fetchBazarrArchiveStatus() {
        return fetchMaintenanceStatus();
    }

    async function applyQualityProfilesToExisting() {
        const btn = el('btn-apply-quality-existing');
        const msgEl = el('apply-quality-existing-msg');
        const tr = isTr();
        const moviePreset = (el('set-movie-quality-preset')?.value || 'balanced_1080p').trim();
        const tvPreset = (el('set-tv-quality-preset')?.value || 'balanced_1080p').trim();
        if (btn) {
            btn.disabled = true;
            btn.innerText = tr ? 'Uygulanıyor...' : 'Applying...';
        }
        if (msgEl) {
            msgEl.style.color = '';
            msgEl.innerText = tr ? 'Radarr ve Sonarr profilleri güncelleniyor...' : 'Updating Radarr and Sonarr profiles...';
        }
        try {
            const res = await fetch('/api/arr/profiles/apply', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    movie_quality_preset: moviePreset,
                    tv_quality_preset: tvPreset,
                }),
            });
            const d = await res.json();
            if (d.status !== 'ok') {
                if (msgEl) {
                    msgEl.style.color = 'var(--red)';
                    msgEl.innerText = d.message || (tr ? 'Hata oluştu' : 'Apply failed');
                }
                return;
            }
            if (!d.radarr_online && !d.sonarr_online) {
                if (msgEl) {
                    msgEl.style.color = 'var(--amber)';
                    msgEl.innerText = tr
                        ? 'Tercihler kaydedildi; uygulama için İndirme Otomasyonu açık olmalıdır.'
                        : 'Presets saved; enable Download Automation to update library items.';
                }
                return;
            }
            const mCnt = Number(d.movies_updated || 0);
            const sCnt = Number(d.series_updated || 0);
            if (msgEl) {
                msgEl.style.color = 'var(--green)';
                msgEl.innerText = (mCnt > 0 || sCnt > 0)
                    ? (tr ? `✓ ${mCnt} film, ${sCnt} dizi güncellendi.` : `✓ Updated ${mCnt} movie(s), ${sCnt} series.`)
                    : (tr ? '✓ Tüm mevcut film ve diziler zaten seçili profilde.' : '✓ All existing movies and series already use the selected profile.');
            }
        } catch (e) {
            if (msgEl) {
                msgEl.style.color = 'var(--red)';
                msgEl.innerText = tr ? 'Sunucuya ulaşılamadı.' : 'Request failed.';
            }
        } finally {
            if (btn) {
                btn.disabled = false;
                btn.innerText = isTr() ? 'Mevcut Kütüphaneye Uygula' : 'Apply to Existing Library';
            }
        }
    }

    function runMaintenanceAction(action) {
        if (typeof triggerAction === 'function') triggerAction(action, '');
    }

    function runBazarrArchiveScanNow() {
        if (typeof triggerAction === 'function') triggerAction('bazarr-archive-scan', '');
    }

    // ---- 5-Step Complete Onboarding Wizard (Preflight, Server, Storage, Modules/Creds, Finish) ----
    const WIZARD_STEPS = 5;

    function syncWizardDependencies() {
        const isJellyfin = !!el('wiz-card-jellyfin')?.classList.contains('selected');
        const dlOn = !!el('wiz-downloads')?.checked;
        const bzOn = dlOn && !!el('wiz-bazarr')?.checked;
        const vpnOn = dlOn && !!el('wiz-vpn')?.checked;
        const musOn = !!el('wiz-music')?.checked;
        const vpnType = el('wiz-vpn-type')?.value || 'wireguard';

        const bazTransWiz = el('wiz-bz-translator')?.value || 'off';
        setDisplay('wiz-jellyfin-creds', isJellyfin, 'flex');
        setDisplay('wiz-plex-creds', !isJellyfin, 'flex');
        setDisplay('wiz-row-bazarr', dlOn, 'flex');
        setDisplay('wiz-bazarr-fields', bzOn, 'flex');
        setDisplay('wiz-bz-gemini-key-wrap', bzOn && bazTransWiz === 'gemini', 'flex');
        setDisplay('wiz-row-vpn', dlOn, 'flex');
        setDisplay('wiz-vpn-fields', vpnOn, 'flex');
        setDisplay('wiz-wg-block', vpnOn && vpnType === 'wireguard', 'grid');
        setDisplay('wiz-ovpn-block', vpnOn && vpnType === 'openvpn', 'grid');
        setDisplay('wiz-row-jellyseerr', isJellyfin && dlOn, 'flex');
        setDisplay('wiz-music-fields', musOn, 'flex');

        const musDesc = el('wiz-music-desc');
        if (musDesc) {
            if (isTr()) {
                musDesc.innerText = isJellyfin
                    ? 'Finamp / Jellyfin + Aurral + Slskd (FLAC keşif & kütüphane)'
                    : 'Plexamp + Aurral + Slskd (FLAC keşif, puanlama & kütüphane)';
            } else {
                musDesc.innerText = isJellyfin
                    ? 'Finamp / Jellyfin + Aurral + Slskd (FLAC discovery & library)'
                    : 'Plexamp + Aurral + Slskd (FLAC discovery, ratings & library)';
            }
        }
    }

    async function loadWizardPreflight() {
        try {
            const resp = await fetch('/api/onboarding/preflight');
            const d = await resp.json();
            const osInfo = d.os || {};
            const rt = d.runtime || {};
            const net = d.network || {};
            const disk = d.disk || {};

            if (el('wiz-pf-os')) el('wiz-pf-os').innerText = `${osInfo.system || '-'} ${osInfo.machine || ''}`.trim();
            const rtReady = !!rt.installed && (rt.is_docker || !!rt.machine_running);
            if (el('wiz-pf-runtime')) {
                const eng = (rt.engine || 'podman').toUpperCase();
                el('wiz-pf-runtime').innerText = rtReady
                    ? `✓ ${eng} Ready`
                    : (rt.installed ? `⚠ ${eng} Stopped` : `✗ ${eng} Missing`);
            }
            setDisplay('wiz-start-rt-btn', !!rt.installed && rt.is_podman && !rt.machine_running, 'inline-flex');
            if (el('wiz-pf-ip')) el('wiz-pf-ip').innerText = net.lan_ip || '127.0.0.1';
            if (el('wiz-pf-disk')) el('wiz-pf-disk').innerText = `${disk.free_gb || 0} GB Free`;

            const ts = net.tailscale || {};
            if (el('wiz-ts-status')) {
                el('wiz-ts-status').innerText = ts.connected
                    ? `✓ ${ts.dns_name || ts.ip}`
                    : (ts.installed ? (isTr() ? 'Kurulu (Bağlı değil)' : 'Installed (Disconnected)') : (isTr() ? 'Kurulu değil' : 'Not installed'));
            }

            const extSel = el('wiz-ext-disk');
            if (extSel) {
                const localLabel = isTr() ? 'Yerel Depolama (Harici Disk Yok)' : 'Local Storage Only (No External Drive)';
                const opts = [`<option value="">${localLabel}</option>`];
                (d.available_drives || []).forEach(drv => {
                    const letter = String(drv.letter || '');
                    const lbl = String(drv.label || letter).replace(/[<>&"]/g, '');
                    const sel = drv.is_selected ? ' selected' : '';
                    opts.push(`<option value="${letter.replace(/"/g, '')}"${sel}>${lbl} (${letter} · ${drv.free_gb} GB / ${drv.total_gb} GB)</option>`);
                });
                extSel.innerHTML = opts.join('');
            }
        } catch (e) {
            if (el('wiz-pf-runtime')) el('wiz-pf-runtime').innerText = 'Check failed';
        }
    }

    async function startWizardRuntime() {
        const btn = el('wiz-start-rt-btn');
        if (btn) btn.disabled = true;
        try {
            await fetch('/api/onboarding/start-runtime', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' });
            await loadWizardPreflight();
        } finally {
            if (btn) btn.disabled = false;
        }
    }

    function openWizard() {
        wizardStep = 1;
        setWizardMediaServer('jellyfin');
        if (el('wiz-downloads')) el('wiz-downloads').checked = false;
        if (el('wiz-bazarr')) el('wiz-bazarr').checked = false;
        if (el('wiz-bz-translator')) el('wiz-bz-translator').value = 'off';
        if (el('wiz-bz-gemini-key')) el('wiz-bz-gemini-key').value = '';
        if (el('wiz-vpn')) el('wiz-vpn').checked = false;
        if (el('wiz-jellyseerr')) el('wiz-jellyseerr').checked = false;
        if (el('wiz-music')) el('wiz-music').checked = false;
        if (el('wiz-idle-exit')) el('wiz-idle-exit').checked = false;
        if (el('wiz-autostart')) el('wiz-autostart').checked = true;
        try {
            const browserTz = Intl.DateTimeFormat().resolvedOptions().timeZone;
            if (browserTz && el('wiz-tz')) el('wiz-tz').value = browserTz;
        } catch (e) {}
        syncWizardDependencies();
        renderWizardStep();
        el('onboarding-modal')?.classList.add('open');
        loadWizardPreflight();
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
        for (let i = 1; i <= WIZARD_STEPS; i++) {
            const pane = document.getElementById(`wiz-step-${i}`);
            const dot = document.getElementById(`wiz-dot-${i}`);
            if (pane) pane.style.display = (i === wizardStep) ? 'flex' : 'none';
            if (dot) dot.classList.toggle('active', i <= wizardStep);
        }
        if (el('wiz-back-btn')) el('wiz-back-btn').style.visibility = wizardStep > 1 ? 'visible' : 'hidden';
        if (el('wiz-next-btn')) el('wiz-next-btn').style.display = wizardStep < WIZARD_STEPS ? 'inline-flex' : 'none';
        if (el('wiz-finish-btn')) el('wiz-finish-btn').style.display = wizardStep === WIZARD_STEPS ? 'inline-flex' : 'none';
    }

    function wizardNext() {
        if (wizardStep < WIZARD_STEPS) {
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
        const musOn = !!el('wiz-music')?.checked;
        const payload = {
            media_server: ms,
            enable_downloads: dlOn,
            enable_bazarr: dlOn && !!el('wiz-bazarr')?.checked,
            enable_vpn: dlOn && !!el('wiz-vpn')?.checked,
            enable_jellyseerr: (ms === 'jellyfin') && dlOn && !!el('wiz-jellyseerr')?.checked,
            enable_music: musOn,
            idle_exit: !!el('wiz-idle-exit')?.checked,
            jellyfin_username: (el('wiz-jf-user')?.value || 'admin').trim(),
            jellyfin_password: (el('wiz-jf-pass')?.value || 'podmedia').trim(),
            plex_claim: (el('wiz-plex-claim')?.value || '').trim(),
            media_dir: (el('wiz-media-dir')?.value || './media').trim(),
            downloads_dir: (el('wiz-downloads-dir')?.value || './downloads').trim(),
            external_disk_letter: (el('wiz-ext-disk')?.value || '').trim(),
            disk_wake_policy: (el('wiz-disk-policy')?.value || 'media_only').trim(),
            subtitle_languages: (el('wiz-sub-langs')?.value || 'tr,en').trim(),
            bazarr_subdl_key: (el('wiz-bz-subdl-key')?.value || '').trim(),
            bazarr_opensubtitles_user: (el('wiz-bz-os-user')?.value || '').trim(),
            bazarr_opensubtitles_pass: (el('wiz-bz-os-pass')?.value || '').trim(),
            bazarr_translator_mode: (el('wiz-bz-translator')?.value || 'off').trim(),
            bazarr_gemini_api_key: (el('wiz-bz-gemini-key')?.value || '').trim(),
            vpn_provider: (el('wiz-vpn-provider')?.value || '').trim(),
            vpn_type: (el('wiz-vpn-type')?.value || '').trim(),
            vpn_countries: (el('wiz-vpn-countries')?.value || '').trim(),
            wg_private_key: (el('wiz-wg-key')?.value || '').trim(),
            wg_addresses: (el('wiz-wg-addr')?.value || '').trim(),
            openvpn_user: (el('wiz-ovpn-user')?.value || '').trim(),
            openvpn_password: (el('wiz-ovpn-pass')?.value || '').trim(),
            slskd_username: (el('wiz-slskd-user')?.value || '').trim(),
            slskd_password: (el('wiz-slskd-pass')?.value || '').trim(),
            listenbrainz_token: (el('wiz-lb-token')?.value || '').trim(),
            timezone: (el('wiz-tz')?.value || 'UTC').trim(),
        };
        const btn = el('wiz-finish-btn');
        if (btn) btn.disabled = true;
        try {
            await fetch('/api/onboarding/complete', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload),
            });
            const shouldStart = !!el('wiz-autostart')?.checked;
            closeWizard();
            if (typeof fetchStatus === 'function') fetchStatus();
            if (typeof fetchHubSummary === 'function') fetchHubSummary(true);
            if (shouldStart && typeof triggerAction === 'function') {
                triggerAction('start-group', 'video');
            }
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
        startWizardRuntime,
        fetchImageStatus,
        renderImageBadges,
        fetchAppUpdateStatus,
        renderAppUpdateUI,
        checkAllUpdatesNow,
        updatePodMediaApp,
        openUpdatesPanel,
        refreshUpdatesPanel,
        fetchMaintenanceStatus,
        renderMaintenanceStatus,
        applyQualityProfilesToExisting,
        runMaintenanceAction,
        fetchBazarrArchiveStatus,
        runBazarrArchiveScanNow,
        updateServiceImage,
        updateAllAvailableImages,
        rollbackServiceImage,
        openWizard,
        closeWizard,
        setWizardMediaServer,
        wizardNext,
        wizardBack,
        finishWizard,
    };
})();
