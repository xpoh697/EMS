/**
 * EMS Scheduler Card
 * Adapted for EMS scheduler based on energy-management-dp-card.js
 */

console.info(
  "%c EMS SCHEDULER %c v0.3.2 ",
  "color: white; background: #2196f3; font-weight: bold; border-radius: 4px 0 0 4px; padding: 2px 6px;",
  "color: white; background: #28a745; font-weight: bold; border-radius: 0 4px 4px 0; padding: 2px 6px;"
);

const MODE_COLORS = {
  'grid_charge': '#2196f3',        // Blue (Charging)
  'discharge': '#ff4500',          // Orange-Red (Discharging)
  'self_consume': '#4caf50',       // Green (Self Consume)
  'idle': '#808080',               // Grey (Idle)
  'idel': '#808080',               // Grey (Idle fallback)
  'pv_charge': '#00bcd4',          // Cyan (PV charging battery)
  'paid_import': '#ffb300',        // Amber (Paid Import)
  'solar_export': '#ff8c00',       // Orange (Solar Export)
  'sale_pv': '#4caf50',            // Green (Normal)
  'sale_pv_no_bat': '#ff8c00',     // Orange (Export PV)
  'sale_pv_bat': '#ff4500',        // Orange-Red (Discharge / export bat)
  'buy': '#2196f3',                // Blue (Charge / buy)
  'stop_sale': '#7da882',          // Faded Green (Stop Sale)
  'OffGrid': '#ff5722',       // Deep Orange / Alert (OffGrid)
  'offgrid': '#ff5722',
  'bat_emergency': '#e91e63',      // Pink (Emergency)
  'no_pv_sale_no_bat': '#607d8b',  // Blue-Grey (Wait)
  'default': '#727272'
};

const MODE_ICONS = {
  'grid_charge': 'mdi:battery-arrow-down',
  'discharge': 'mdi:battery-arrow-up',
  'self_consume': 'mdi:home-lightning-bolt',
  'idle': 'mdi:sleep',
  'idel': 'mdi:sleep',
  'pv_charge': 'mdi:solar-power-variant',
  'paid_import': 'mdi:transmission-tower',
  'solar_export': 'mdi:solar-power',
  'sale_pv': 'mdi:solar-power-variant',
  'sale_pv_no_bat': 'mdi:solar-power',
  'sale_pv_bat': 'mdi:battery-arrow-up',
  'buy': 'mdi:battery-arrow-down',
  'stop_sale': 'mdi:home-lightning-bolt',
  'OffGrid': 'mdi:transmission-tower-off',
  'offgrid': 'mdi:transmission-tower-off',
  'bat_emergency': 'mdi:alert-octagon',
  'no_pv_sale_no_bat': 'mdi:clock-outline',
  'default': 'mdi:help-circle'
};

const MODE_LABELS = {
  'sale_pv': 'Normal',
  'sale_pv_no_bat': 'Export PV',
  'sale_pv_bat': 'Discharge',
  'buy': 'Charge',
  'stop_sale': 'Stop Sale',
  'OffGrid': 'OffGrid',
  'offgrid': 'OffGrid',
  'bat_emergency': 'Emergency',
  'no_pv_sale_no_bat': 'Wait',
  'idel': 'Idle',
  'idle': 'Idle',
  // keep fallbacks for raw DP modes
  'grid_charge': 'Grid Charge',
  'discharge': 'Discharge',
  'self_consume': 'Self Consume',
  'pv_charge': 'PV Charge',
  'paid_import': 'Paid Import',
  'solar_export': 'Solar Export'
};

function getSocInfo(soc) {
  if (soc === undefined || soc === null) {
    return { icon: 'mdi:battery-unknown', color: 'rgba(255,255,255,0.2)', percent: '' };
  }

  const val = parseFloat(soc);
  let color = '#ff6b6b'; // Coral Red (Low)
  let icon = 'mdi:battery-20';

  if (val >= 75) {
    color = '#66bb6a'; // Fresh Green (High)
  } else if (val >= 60) {
    color = '#a5d6a7'; // Light Green (Medium-High)
  } else if (val >= 40) {
    color = '#ffe082'; // Amber Yellow (Medium)
  } else if (val >= 25) {
    color = '#ffb74d'; // Orange (Medium-Low)
  }

  if (val >= 95) icon = 'mdi:battery';
  else if (val >= 85) icon = 'mdi:battery-90';
  else if (val >= 75) icon = 'mdi:battery-80';
  else if (val >= 65) icon = 'mdi:battery-70';
  else if (val >= 55) icon = 'mdi:battery-60';
  else if (val >= 45) icon = 'mdi:battery-50';
  else if (val >= 35) icon = 'mdi:battery-40';
  else if (val >= 25) icon = 'mdi:battery-30';
  else if (val >= 15) icon = 'mdi:battery-20';
  else icon = 'mdi:battery-10';

  return { icon, color, percent: val.toFixed(0) };
}

class EmsSchedulerCard extends HTMLElement {
  constructor() {
    super();
    this._initialized = false;
    this._activeTab = 'plan';
    this._selectedDay = 'today';
    this._userSelectedDay = false;
    this._lastStatsKey = null;
    this._consumptionEntityId = 'sensor.load_consumption_2'; // fallback until WS resolves
    this._wsConfigFetched = false;
    this._cardId = Math.random().toString(36).substr(2, 9);
  }

  set hass(hass) {
    this._hass = hass;
    if (!this._initialized && this.shadowRoot) {
      this._updateContent();
    } else if (this._initialized) {
      this._fetchWsConfig();
      this._updateUI();
    }
  }

  setConfig(config) {
    this._cleanupTemplateSubscriptions();
    this._config = config;
    if (!this.shadowRoot) {
      this.attachShadow({ mode: 'open' });
      this._initLayout();
    }
    // Allow explicit override via YAML config
    if (config.consumption_entity) {
      this._consumptionEntityId = config.consumption_entity;
      this._wsConfigFetched = true;
    }
  }

  disconnectedCallback() {
    this._cleanupTemplateSubscriptions();
  }

  _fetchWsConfig() {
    if (this._wsConfigFetched || !this._hass) return;
    this._wsConfigFetched = true; // mark early to prevent parallel calls
    this._hass.connection.sendMessagePromise({
      type: 'ems/get_boiler_config'
    }).then(result => {
      if (result && result.consumption_entity) {
        this._consumptionEntityId = result.consumption_entity;
        this._configEntryId = result.entry_id;
        console.info('[EmsCard] consumption_entity resolved:', this._consumptionEntityId);
        // Reset chart cache so it redraws with the correct entity
        const container = this.shadowRoot && this.shadowRoot.getElementById('chart-svg-container');
        if (container) container._lastStatsKey = null;
        const solarContainer = this.shadowRoot && this.shadowRoot.getElementById('solar-chart-svg-container');
        if (solarContainer) solarContainer._lastSolarKey = null;
        const priceContainer = this.shadowRoot && this.shadowRoot.getElementById('price-chart-svg-container');
        if (priceContainer) priceContainer._lastPriceKey = null;
        if (this._activeTab === 'stats') {
          this._drawStatsChart();
          this._drawSolarChart();
          this._drawPriceChart();
        }
      }
    }).catch(err => {
      console.warn('[EmsCard] WS config fetch failed, using fallback entity:', err);
    });
  }

  _resolveConfigValue(key, defaultVal) {
    const raw = this._config ? this._config[key] : undefined;
    return raw !== undefined ? raw : defaultVal;
  }

  _initLayout() {
    this.shadowRoot.innerHTML = `
      <style>
        :host {
          --card-bg: var(--ha-card-background, var(--card-background-color, #1a1a1a));
          --primary-text: var(--primary-text-color, #ffffff);
          --secondary-text: var(--secondary-text-color, #aaaaaa);
          --accent: #03a9f4;
          --font-family: 'Outfit', 'Inter', sans-serif;
          color-scheme: dark;
        }
        ha-card {
          padding: 24px;
          border-radius: 28px;
          background: var(--card-bg);
          box-shadow: 0 12px 48px rgba(0,0,0,0.3);
          font-family: var(--font-family);
          color: var(--primary-text);
          position: relative;
        }
        .header { display: flex; justify-content: space-between; align-items: center; margin-bottom: 16px; }
        .title { font-size: 1.1rem; font-weight: 800; opacity: 0.8; }
        .status-badge { 
          padding: 4px 10px; 
          border-radius: 10px; 
          font-size: 0.7rem; 
          font-weight: 800; 
          text-transform: uppercase; 
          border: 1px solid rgba(255,255,255,0.1); 
          background: rgba(255,255,255,0.02);
        }

        .vacation-banner {
          background: rgba(244, 67, 54, 0.12);
          border: 1px solid rgba(244, 67, 54, 0.3);
          border-radius: 16px;
          padding: 10px 14px;
          margin-bottom: 16px;
          display: flex;
          align-items: center;
          gap: 10px;
          color: #ef5350;
          font-size: 0.8rem;
          font-weight: 800;
          box-shadow: 0 4px 12px rgba(244, 67, 54, 0.08);
        }
        .vacation-banner ha-icon {
          --mdc-icon-size: 18px;
          color: #ef5350;
          animation: plane-bounce 2s infinite ease-in-out;
        }
        @keyframes plane-bounce {
          0%, 100% { transform: translateY(0); }
          50% { transform: translateY(-3px); }
        }

        .grid-outage-banner {
          background: rgba(244, 67, 54, 0.18);
          border: 1px solid rgba(244, 67, 54, 0.6);
          border-radius: 16px;
          padding: 12px 16px;
          margin-bottom: 16px;
          display: flex;
          align-items: center;
          gap: 12px;
          color: #ff3b30;
          font-size: 0.82rem;
          font-weight: 800;
          letter-spacing: 0.3px;
          box-shadow: 0 0 16px rgba(244, 67, 54, 0.35);
          animation: emergency-pulse 1.2s infinite ease-in-out;
        }
        .grid-outage-banner ha-icon {
          --mdc-icon-size: 22px;
          color: #ff3b30;
          animation: icon-pulse 1.2s infinite ease-in-out;
        }
        .status-badge.badge-outage {
          background: rgba(244, 67, 54, 0.2) !important;
          border-color: #ff3b30 !important;
          color: #ff3b30 !important;
          animation: emergency-pulse 1.2s infinite ease-in-out;
        }
        @keyframes emergency-pulse {
          0%, 100% {
            opacity: 1;
            border-color: rgba(244, 67, 54, 0.9);
            box-shadow: 0 0 18px rgba(244, 67, 54, 0.55);
          }
          50% {
            opacity: 0.45;
            border-color: rgba(244, 67, 54, 0.25);
            box-shadow: 0 0 4px rgba(244, 67, 54, 0.1);
          }
        }
        @keyframes icon-pulse {
          0%, 100% { transform: scale(1.1); }
          50% { transform: scale(0.92); }
        }

        .stats-panel {
          background: rgba(255,255,255,0.02);
          border: 1px solid rgba(255,255,255,0.08);
          border-radius: 24px;
          padding: 16px;
          margin-bottom: 24px;
          display: flex;
          flex-direction: column;
          gap: 16px;
        }

        .hero-row {
          display: grid;
          grid-template-columns: 1fr 1fr;
          gap: 10px;
        }
        
        .hero-badge {
          height: 64px;
          border-radius: 16px;
          display: flex;
          flex-direction: column;
          align-items: center;
          justify-content: center;
          background: rgba(255,255,255,0.03);
          border: 1px solid rgba(255,255,255,0.04);
          transition: all 0.4s ease;
          cursor: pointer;
        }
        .hero-badge:hover { background: rgba(255,255,255,0.08); transform: translateY(-2px); }
        .hero-val { font-size: 1.6rem; font-weight: 900; line-height: 1; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; max-width: 100%; }
        .hero-label { font-size: 0.65rem; font-weight: 800; opacity: 0.5; text-transform: uppercase; margin-top: 4px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; max-width: 100%; }

        .stats-grid { 
          display: grid; 
          grid-template-columns: repeat(auto-fit, minmax(85px, 1fr)); 
          gap: 8px; 
          width: 100%; 
        }
        .stat-card { 
          background: rgba(255,255,255,0.02); 
          padding: 8px 10px; 
          border-radius: 12px; 
          border: 1px solid rgba(255,255,255,0.03); 
          text-align: center; 
          cursor: pointer; 
          transition: all 0.2s; 
        }
        .stat-card:hover { background: rgba(255,255,255,0.08); border-color: rgba(255,255,255,0.2); }
        .stat-card:active { transform: scale(0.96); }
        .stat-label { font-size: 0.55rem; font-weight: 800; color: var(--secondary-text); text-transform: uppercase; margin-bottom: 2px; display: block; opacity: 0.7; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; pointer-events: none; }
        .stat-value { font-size: 0.9rem; font-weight: 800; color: white; line-height: 1.1; pointer-events: none; }

        .section-header { 
          display: flex; 
          align-items: center; 
          justify-content: space-between; 
          font-size: 0.8rem; 
          font-weight: 900; 
          color: #4dabf5; 
          margin: 12px 0 6px; 
          letter-spacing: 0.05em; 
          border-bottom: 1px solid rgba(255,255,255,0.1); 
          padding-bottom: 3px; 
        }
        .forecast-badge {
          display: inline-flex;
          align-items: center;
          gap: 4px;
          font-size: 0.65rem;
          font-weight: 700;
          letter-spacing: 0.05em;
          text-transform: uppercase;
          padding: 1px 7px;
          border-radius: 4px;
          background: rgba(33, 150, 243, 0.15);
          color: #64b5f6;
          border: 1px solid rgba(100, 181, 246, 0.4);
        }
        .timeline-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(70px, 1fr)); gap: 4px; margin-bottom: 6px; }
        
        .hour-bar {
          border-radius: 8px;
          padding: 0;
          aspect-ratio: 1 / 1;
          cursor: pointer;
          position: relative;
          background: transparent;
          overflow: visible;
        }
        .bar-content {
          padding: 2px 1px;
          display: flex;
          flex-direction: column;
          align-items: center;
          justify-content: center;
          height: 100%;
          width: 100%;
          border-radius: 14px;
          border: 1px solid transparent;
          text-shadow: 0 1px 2px rgba(0,0,0,0.5);
          transition: transform 0.2s ease, box-shadow 0.2s ease, filter 0.2s ease;
          box-sizing: border-box;
        }
        .hour-bar:hover .bar-content {
          transform: scale(1.05);
          box-shadow: 0 12px 30px rgba(0,0,0,0.7);
          filter: brightness(1.3);
          z-index: 10;
          border-color: rgba(255,255,255,0.4);
        }
        .hour-bar.active .bar-content {
          border-width: 2px;
          box-shadow: 0 4px 12px rgba(0,0,0,0.2);
        }

        .hour-bar.manual-glow .bar-content {
          border-style: solid !important;
          border-width: 2px !important;
          box-shadow: inset 0 0 12px rgba(255, 255, 255, 0.3) !important;
        }

        .manual-indicator {
          position: absolute;
          top: 3px;
          right: 5px;
          color: #ffffff;
          --mdc-icon-size: 14px;
          z-index: 20;
          pointer-events: none;
        }
        .h-icon { --mdc-icon-size: 18px; margin-top: 5px; margin-bottom: 1px; }
        .h-time { font-size: 0.85rem; font-weight: 900; color: white; line-height: 1; }
        .h-prices { display: flex; gap: 4px; margin: 2px 0; }
        .price-buy { font-size: 0.6rem; font-weight: 800; color: #90caf9; }
        .price-sell { font-size: 0.6rem; font-weight: 800; color: #a5d6a7; }
        .h-mode { font-size: 0.55rem; font-weight: 800; text-align: center; line-height: 1; margin-top: 2px; text-transform: uppercase; letter-spacing: 0.02em; }
        .h-soc-top-left {
          position: absolute;
          top: 2px;
          left: 4px;
          display: flex;
          align-items: center;
          gap: 1.5px;
          line-height: 1;
          pointer-events: none;
        }
        .h-soc-top-left ha-icon {
          --mdc-icon-size: 11px;
          margin-bottom: 0.5px;
        }
        .h-soc-percent {
          font-size: 0.55rem;
          font-weight: 900;
          letter-spacing: -0.02em;
        }

        .btn {
          height: 52px;
          background: rgba(255,255,255,0.06);
          border: 1px solid rgba(255,255,255,0.1);
          border-radius: 16px;
          font-size: 0.85rem;
          font-weight: 800;
          cursor: pointer;
          transition: all 0.2s;
          display: flex;
          align-items: center;
          justify-content: center;
          gap: 8px;
          color: white;
          white-space: nowrap;
        }
        .btn:hover { background: var(--accent); border-color: var(--accent); transform: translateY(-2px); box-shadow: 0 4px 12px rgba(3, 169, 244, 0.3); }
        .btn.active { background: var(--accent); border-color: var(--accent); box-shadow: inset 0 2px 4px rgba(0,0,0,0.2); }
        .btn ha-icon { --mdc-icon-size: 20px; }

        /* Modal Styles */
        .modal-overlay {
          position: fixed; top: 0; left: 0; width: 100%; height: 100%;
          background: rgba(0,0,0,0.7); backdrop-filter: blur(8px);
          display: none; align-items: center; justify-content: center; z-index: 1000;
        }
        .modal-overlay.open { display: flex; }
        .modal-card {
          background: #1e1e1e; width: 95%; max-width: 380px;
          border-radius: 32px; padding: 32px; border: 1px solid rgba(255,255,255,0.1);
          box-shadow: 0 30px 80px rgba(0,0,0,0.6);
          color: white;
        }
        .modal-header { font-size: 1.4rem; font-weight: 900; margin-bottom: 28px; display: flex; justify-content: space-between; align-items: center; }
        .modal-close { cursor: pointer; opacity: 0.6; transition: opacity 0.2s; }
        .modal-close:hover { opacity: 1; }
        .modal-body { display: flex; flex-direction: column; gap: 24px; }
        .form-group { display: flex; flex-direction: column; gap: 10px; }
        .form-label { font-size: 0.8rem; font-weight: 900; color: #4dabf5; text-transform: uppercase; letter-spacing: 0.05em; }
        .modal-info-grid {
          background: rgba(255, 255, 255, 0.03);
          border: 1px solid rgba(255, 255, 255, 0.08);
          border-radius: 24px;
          padding: 20px;
          margin-bottom: 20px;
          display: flex;
          flex-direction: column;
          gap: 14px;
          box-shadow: inset 0 1px 1px rgba(255,255,255,0.1), 0 8px 32px rgba(0,0,0,0.2);
        }
        .info-row {
          display: flex;
          justify-content: space-between;
          align-items: center;
          font-size: 0.95rem;
          color: rgba(255, 255, 255, 0.7);
          padding-bottom: 10px;
          border-bottom: 1px solid rgba(255, 255, 255, 0.06);
        }
        .info-row:last-child {
          border-bottom: none;
          padding-bottom: 0;
        }
        .info-label {
          display: flex;
          align-items: center;
          gap: 8px;
          font-size: 0.75rem;
          color: rgba(255, 255, 255, 0.45);
          font-weight: 800;
          text-transform: uppercase;
          letter-spacing: 0.05em;
        }
        .info-icon {
          --mdc-icon-size: 18px;
          color: #90caf9;
        }
        .info-icon.solar-color { color: #ffe082; }
        .info-icon.power-color { color: #f48fb1; }
        .info-icon.battery-color { color: #a5d6a7; }
        
        .info-value {
          color: #fff;
          font-family: 'Roboto Mono', monospace;
          font-size: 0.95rem;
          font-weight: 600;
        }
        .color-buy { color: #ff6b6b; font-weight: 700; }
        .color-sell { color: #66bb6a; font-weight: 700; }
        .color-gen { color: #ffe082; font-weight: 700; }
        .color-load { color: #ff6b6b; font-weight: 700; }
        .color-boiler { color: #90caf9; font-weight: 700; }
        .divider { color: rgba(255, 255, 255, 0.25); font-weight: 300; }
        .unit-text { color: rgba(255, 255, 255, 0.45); font-size: 0.85rem; font-weight: 400; }
        
        .soc-badge {
          background: rgba(76, 175, 80, 0.15);
          border: 1px solid rgba(76, 175, 80, 0.3);
          padding: 4px 10px;
          border-radius: 12px;
          box-shadow: 0 0 10px rgba(76, 175, 80, 0.15);
        }
        .soc-badge b {
          color: #81c784;
          font-family: 'Roboto Mono', monospace;
          font-size: 0.95rem;
          font-weight: 700;
        }
        
        .reason-box {
          background: rgba(255, 255, 255, 0.02);
          border-left: 3px solid #03a9f4;
          border-radius: 6px;
          padding: 10px 12px;
          margin-top: 4px;
          display: flex;
          align-items: flex-start;
          gap: 10px;
          font-size: 0.8rem;
          color: rgba(255, 255, 255, 0.65);
          line-height: 1.35;
        }
        .reason-icon {
          --mdc-icon-size: 16px;
          color: #03a9f4;
          flex-shrink: 0;
          margin-top: 1px;
        }
        
        select {
          background: rgba(255,255,255,0.08); border: 1px solid rgba(255,255,255,0.15);
          border-radius: 16px; padding: 14px; color: white; font-family: inherit; font-size: 1.1rem;
          cursor: pointer; outline: none; appearance: none;
          background-image: url("data:image/svg+xml;charset=US-ASCII,%3Csvg%20xmlns%3D%22http%3A%2F%2Fwww.w3.org%2F2000%2Fsvg%22%20width%3D%2224%22%20height%3D%2224%22%20viewBox%3D%220%200%2024%2024%22%20fill%3D%22none%22%20stroke%3D%22white%22%20stroke-width%3D%222%22%20stroke-linecap%3D%22round%22%20stroke-linejoin%3D%22round%22%3E%3Cpolyline%20points%3D%226%209%2012%2015%2018%209%22%3E%3C%2Fpolyline%3E%3C%2Fsvg%3E");
          background-repeat: no-repeat; background-position: right 14px center; background-size: 18px;
        }
        select option { background: #2a2a2a; color: white; padding: 10px; }

        .modal-footer { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; margin-top: 32px; }
        .btn-save { background: #03a9f4; color: white; border: none; box-shadow: 0 4px 15px rgba(3,169,244,0.3); }
        .btn-clear { background: rgba(255,255,255,0.05); color: #ff5252; border: 1px solid rgba(255,82,82,0.2); }
        .btn:active { transform: scale(0.95); }
        .version-tag { position: absolute; bottom: 4px; right: 8px; font-size: 0.5rem; opacity: 0.3; color: var(--secondary-text); pointer-events: none; }

        /* SOC Slider styles */
        .soc-slider-group {
          display: none;
          flex-direction: column;
          gap: 10px;
          margin-top: 4px;
          padding: 14px 16px;
          background: rgba(255,255,255,0.04);
          border: 1px solid rgba(255,255,255,0.1);
          border-radius: 16px;
          animation: fadeIn 0.2s ease;
        }
        .soc-slider-group.visible { display: flex; }
        @keyframes fadeIn { from { opacity: 0; transform: translateY(-4px); } to { opacity: 1; transform: translateY(0); } }
        .soc-slider-label-row {
          display: flex;
          justify-content: space-between;
          align-items: center;
        }
        .soc-slider-val {
          font-size: 1.1rem;
          font-weight: 900;
          color: #03a9f4;
          font-family: 'Roboto Mono', monospace;
        }
        input[type=range] {
          width: 100%;
          accent-color: #03a9f4;
          cursor: pointer;
          height: 6px;
        }

        /* Tabs */
        .tabs-row {
          display: flex;
          gap: 0;
          margin-bottom: 20px;
          border-bottom: 1px solid rgba(255, 255, 255, 0.08);
          padding-bottom: 0;
        }
        .tab-btn {
          background: transparent;
          border: none;
          color: var(--secondary-text);
          font-family: var(--font-family);
          font-size: 0.95rem;
          font-weight: 800;
          padding: 8px 20px;
          cursor: pointer;
          position: relative;
          transition: color 0.25s ease;
          letter-spacing: 0.02em;
        }
        .tab-btn.active {
          color: #03a9f4;
        }
        .tab-btn.active::after {
          content: '';
          position: absolute;
          bottom: -1px;
          left: 0;
          width: 100%;
          height: 2px;
          background: #03a9f4;
          box-shadow: 0 0 10px rgba(3, 169, 244, 0.8);
          border-radius: 2px 2px 0 0;
        }
        .hidden { display: none !important; }

        /* Stats View */
        .stats-header {
          display: flex;
          justify-content: space-between;
          align-items: center;
          margin-bottom: 14px;
        }
        .stats-title {
          font-size: 0.85rem;
          font-weight: 900;
          color: #4dabf5;
          text-transform: uppercase;
          letter-spacing: 0.05em;
        }
        .day-select {
          background: rgba(255, 255, 255, 0.05);
          border: 1px solid rgba(255, 255, 255, 0.1);
          border-radius: 12px;
          padding: 6px 32px 6px 12px;
          color: var(--primary-text);
          font-family: var(--font-family);
          font-size: 0.78rem;
          font-weight: 700;
          cursor: pointer;
          outline: none;
          appearance: none;
          background-image: url("data:image/svg+xml;charset=US-ASCII,%3Csvg%20xmlns%3D%22http%3A%2F%2Fwww.w3.org%2F2000%2Fsvg%22%20width%3D%2224%22%20height%3D%2224%22%20viewBox%3D%220%200%2024%2024%22%20fill%3D%22none%22%20stroke%3D%22white%22%20stroke-width%3D%222%22%20stroke-linecap%3D%22round%22%20stroke-linejoin%3D%22round%22%3E%3Cpolyline%20points%3D%226%209%2012%2015%2018%209%22%3E%3C%2Fpolyline%3E%3C%2Fsvg%3E");
          background-repeat: no-repeat;
          background-position: right 8px center;
          background-size: 14px;
          transition: border-color 0.2s;
        }
        .day-select:hover { border-color: rgba(255, 255, 255, 0.25); }
        .day-select option { background: #1e1e1e; color: white; }
        .chart-container {
          position: relative;
          background: rgba(255, 255, 255, 0.02);
          border: 1px solid rgba(255, 255, 255, 0.05);
          border-radius: 20px;
          padding: 16px 12px 8px 4px;
        }
        .chart-legend {
          display: flex;
          gap: 16px;
          justify-content: center;
          margin-top: 8px;
        }
        .legend-item {
          display: flex;
          align-items: center;
          gap: 6px;
          font-size: 0.72rem;
          font-weight: 700;
          color: rgba(255,255,255,0.6);
        }
        .legend-color {
          width: 16px;
          height: 6px;
          border-radius: 3px;
        }
        .chart-tooltip {
          position: absolute;
          background: rgba(22, 22, 30, 0.97);
          border: 1px solid rgba(255, 255, 255, 0.12);
          border-radius: 12px;
          padding: 10px 14px;
          pointer-events: none;
          opacity: 0;
          transition: opacity 0.15s ease;
          z-index: 100;
          font-size: 0.75rem;
          color: white;
          box-shadow: 0 4px 24px rgba(0,0,0,0.6);
          backdrop-filter: blur(6px);
          min-width: 150px;
        }
        .tooltip-hour {
          font-weight: 900;
          margin-bottom: 5px;
          padding-bottom: 4px;
          border-bottom: 1px solid rgba(255, 255, 255, 0.08);
          color: #03a9f4;
          font-size: 0.8rem;
        }
        .tooltip-row {
          display: flex;
          justify-content: space-between;
          gap: 10px;
          margin: 3px 0;
        }
        .tooltip-label { opacity: 0.55; font-weight: 600; }
        .tooltip-val { font-weight: 800; font-family: 'Roboto Mono', monospace; }
      </style>
      <ha-card>
        <div class="header">
          <div class="title">EMS Scheduler</div>
          <div id="status-badge" class="status-badge">AI Operational</div>
        </div>
        <div id="vacation-banner" class="vacation-banner hidden">
          <ha-icon icon="mdi:airplane"></ha-icon>
          <span>Режим отпуска активирован</span>
        </div>
        <div id="grid-outage-banner" class="grid-outage-banner hidden">
          <ha-icon icon="mdi:transmission-tower-off"></ha-icon>
          <span id="grid-outage-text">ВНИМАНИЕ: СЕТЬ 230В ОТСУТСТВУЕТ! Аварийный режим OffGrid (питание дома от АКБ/СЭС)</span>
        </div>

        <div class="tabs-row">
          <button class="tab-btn active" id="tab-plan-btn">Plan</button>
          <button class="tab-btn" id="tab-stats-btn">Statistics</button>
        </div>

        <!-- Plan View -->
        <div id="plan-view">
          <div class="stats-panel">
            <div class="hero-row">
              <div id="soc-hero" class="hero-badge" onclick="this.getRootNode().host._handleSocClick()">
                <span id="soc-val" class="hero-val">--</span>
                <span class="hero-label">Battery SOC</span>
              </div>
              <div id="profit-hero" class="hero-badge" onclick="this.getRootNode().host._handleProfitClick()">
                <span id="profit-val" class="hero-val">--</span>
                <span id="profit-label" class="hero-label">Est. Value</span>
              </div>
            </div>
             <div class="stats-grid" id="stats-container">
               <div class="stat-card" id="dp-advice-card" onclick="this.getRootNode().host._handleMoreInfo('sensor.dp')">
                 <span class="stat-label">Remaining charge price</span>
                 <div class="stat-value" id="proj-morning">--</div>
               </div>
             </div>
          </div>
          <div id="timeline-container"></div>
        </div>

        <!-- Statistics View -->
        <div id="stats-view" class="hidden">
          <!-- Unified Daily History (Last 30 Days) -->
          <div class="stats-header">
            <span class="stats-title">Unified Daily History (Last 30 Days)</span>
            <select id="history-day-select" class="day-select">
              <option value="">Loading dates...</option>
            </select>
          </div>
          <div class="chart-container" style="margin-bottom: 24px;">
            <div id="history-chart-tooltip" class="chart-tooltip"></div>
            <div id="history-chart-svg-container"></div>
            <div class="chart-legend" style="display: grid; grid-template-columns: repeat(4, 1fr); gap: 8px; justify-items: start; margin-top: 12px; padding: 0 8px;">
              <div class="legend-item">
                <div class="legend-color" style="background: #ffd54f;"></div>
                <span>PV Gen</span>
              </div>
              <div class="legend-item">
                <div class="legend-color" style="background: #0288d1;"></div>
                <span>Import</span>
              </div>
              <div class="legend-item">
                <div class="legend-color" style="background: #ef5350;"></div>
                <span>Export</span>
              </div>
              <div class="legend-item">
                <div class="legend-color" style="background: #ffa726;"></div>
                <span>House Load</span>
              </div>
              <div class="legend-item">
                <div class="legend-color" style="background: #26a69a;"></div>
                <span>Bat Disch</span>
              </div>
              <div class="legend-item">
                <div class="legend-color" style="background: #4dd0e1; height: 2px; border-radius: 0;"></div>
                <span>SOC</span>
              </div>
              <div class="legend-item">
                <div class="legend-color" style="background: #ff5252; height: 2px; border-radius: 0;"></div>
                <span>Buy Price</span>
              </div>
              <div class="legend-item">
                <div class="legend-color" style="background: #4caf50; height: 2px; border-radius: 0;"></div>
                <span>Sell Price</span>
              </div>
            </div>
          </div>

          <!-- Load Consumption Profile -->
          <div class="stats-header">
            <span class="stats-title">Load Consumption Profile</span>
            <select id="day-select" class="day-select">
              <option value="today">Today / Avg Today</option>
              <option value="p50_today">Today / P50 (Median)</option>
              <option value="p85_today">Today / P85 (Conservative)</option>
              <option value="p50_workday">Workday P50</option>
              <option value="p85_workday">Workday P85</option>
              <option value="p50_weekend">Weekend P50</option>
              <option value="p85_weekend">Weekend P85</option>
              <option value="monday">Monday Average</option>
              <option value="tuesday">Tuesday Average</option>
              <option value="wednesday">Wednesday Average</option>
              <option value="thursday">Thursday Average</option>
              <option value="friday">Friday Average</option>
              <option value="saturday">Saturday Average</option>
              <option value="sunday">Sunday Average</option>
            </select>
          </div>
          <div class="chart-container" style="margin-bottom: 24px;">
            <div id="chart-tooltip" class="chart-tooltip"></div>
            <div id="chart-svg-container"></div>
            <div class="chart-legend">
              <div class="legend-item">
                <div class="legend-color" style="background: linear-gradient(to bottom, #03a9f4, rgba(3,169,244,0.1));"></div>
                <span>Actual Today</span>
              </div>
              <div class="legend-item">
                <div class="legend-color" style="background: #ffe082;"></div>
                <span>Average Profile</span>
              </div>
              <div class="legend-item">
                <div class="legend-color" style="background: #26a69a;"></div>
                <span>Average (no Boiler)</span>
              </div>
            </div>
          </div>

          <!-- Solar Generation Profile -->
          <div class="stats-header">
            <span class="stats-title">Solar Generation & Forecast</span>
          </div>
          <div class="chart-container" style="margin-bottom: 24px;">
            <div id="solar-chart-tooltip" class="chart-tooltip"></div>
            <div id="solar-chart-svg-container"></div>
            <div class="chart-legend">
              <div class="legend-item">
                <div class="legend-color" style="background: linear-gradient(to bottom, #ff9800, rgba(255,152,0,0.1));"></div>
                <span>Actual Today</span>
              </div>
              <div class="legend-item">
                <div class="legend-color" style="background: #ffd54f;"></div>
                <span>Today Forecast</span>
              </div>
              <div class="legend-item">
                <div class="legend-color" style="background: repeating-linear-gradient(90deg, #4dd0e1 0px, #4dd0e1 5px, transparent 5px, transparent 8px);"></div>
                <span>Tomorrow Forecast</span>
              </div>
            </div>
          </div>

          <!-- Electricity Prices Horizon -->
          <div class="stats-header">
            <span class="stats-title">Electricity Prices Horizon</span>
          </div>
          <div class="chart-container">
            <div id="price-chart-tooltip" class="chart-tooltip"></div>
            <div id="price-chart-svg-container"></div>
            <div class="chart-legend">
              <div class="legend-item">
                <div class="legend-color" style="background: #ff5252;"></div>
                <span>Buy Price</span>
              </div>
              <div class="legend-item">
                <div class="legend-color" style="background: #4caf50;"></div>
                <span>Sell Price</span>
              </div>
            </div>
          </div>

          <!-- Optimization Diagnostic -->
          <div class="stats-header" style="margin-top: 24px; border-top: 1px solid rgba(255,255,255,0.08); padding-top: 16px;">
            <span class="stats-title" style="color: rgba(255, 255, 255, 0.4); font-size: 0.8rem;">Optimization Diagnostic</span>
          </div>
          <div class="diagnostic-grid" style="display: grid; grid-template-columns: 1fr 1fr; gap: 12px; margin-top: 12px;">
            <div style="background: rgba(255, 255, 255, 0.02); border: 1px solid rgba(255, 255, 255, 0.05); padding: 12px; border-radius: 16px; display: flex; flex-direction: column; align-items: center; justify-content: center; text-align: center;">
              <span style="font-size: 0.72rem; color: rgba(255, 255, 255, 0.4); font-weight: 700; text-transform: uppercase; margin-bottom: 4px;">Last Calculation</span>
              <span id="dp-calc-time" style="font-size: 0.85rem; font-weight: 800; color: #4dabf5; font-family: 'Roboto Mono', monospace;">--</span>
            </div>
            <div style="background: rgba(255, 255, 255, 0.02); border: 1px solid rgba(255, 255, 255, 0.05); padding: 12px; border-radius: 16px; display: flex; flex-direction: column; align-items: center; justify-content: center; text-align: center;">
              <span style="font-size: 0.72rem; color: rgba(255, 255, 255, 0.4); font-weight: 700; text-transform: uppercase; margin-bottom: 4px;">Calculation Duration</span>
              <span id="dp-calc-duration" style="font-size: 0.85rem; font-weight: 800; color: #ffd54f; font-family: 'Roboto Mono', monospace;">--</span>
            </div>
            <div style="background: rgba(255, 255, 255, 0.02); border: 1px solid rgba(255, 255, 255, 0.05); padding: 12px; border-radius: 16px; display: flex; flex-direction: column; align-items: center; justify-content: center; text-align: center;">
              <span style="font-size: 0.72rem; color: rgba(255, 255, 255, 0.4); font-weight: 700; text-transform: uppercase; margin-bottom: 4px;">Today's PV Factor</span>
              <span id="solar-curr-factor" style="font-size: 0.85rem; font-weight: 800; color: #ff9800; font-family: 'Roboto Mono', monospace;">--</span>
            </div>
            <div style="background: rgba(255, 255, 255, 0.02); border: 1px solid rgba(255, 255, 255, 0.05); padding: 12px; border-radius: 16px; display: flex; flex-direction: column; align-items: center; justify-content: center; text-align: center;">
              <span style="font-size: 0.72rem; color: rgba(255, 255, 255, 0.4); font-weight: 700; text-transform: uppercase; margin-bottom: 4px;">7-Day Avg PV Factor</span>
              <span id="solar-avg-factor" style="font-size: 0.85rem; font-weight: 800; color: #4dd0e1; font-family: 'Roboto Mono', monospace;">--</span>
            </div>
          </div>
        </div>

        <!-- Hourly Modal -->
        <div id="modal" class="modal-overlay">
          <div class="modal-card">
            <div class="modal-header">
              <span id="modal-title">Edit Hour</span>
              <span class="modal-close" onclick="this.getRootNode().host._closeModal()"><ha-icon icon="mdi:close"></ha-icon></span>
            </div>
            <div class="modal-body">
              <div class="modal-info-grid">
                <div class="info-row">
                  <span class="info-label">
                    <ha-icon icon="mdi:swap-horizontal" class="info-icon"></ha-icon>
                    <span>Buy / Sell</span>
                  </span>
                  <b class="info-value">
                    <span id="info-buy" class="color-buy">-</span>
                    <span class="divider"> / </span>
                    <span id="info-sell" class="color-sell">-</span>
                    <span id="info-currency" class="unit-text"></span>
                  </b>
                </div>
                <div class="info-row">
                  <span class="info-label">
                    <ha-icon icon="mdi:lightning-bolt" class="info-icon solar-color"></ha-icon>
                    <span>Gen / Load / Boiler</span>
                  </span>
                  <b class="info-value">
                    <span id="info-gen" class="color-gen">-</span>
                    <span class="divider"> / </span>
                    <span id="info-load" class="color-load">-</span>
                    <span class="divider"> / </span>
                    <span id="info-boiler" class="color-boiler">-</span>
                    <span class="unit-text"> kWh</span>
                  </b>
                </div>
                <div class="info-row" id="info-power-row">
                  <span class="info-label">
                    <ha-icon icon="mdi:flash-outline" class="info-icon power-color"></ha-icon>
                    <span>Power / Amps</span>
                  </span>
                  <b id="info-power" class="info-value">-</b>
                </div>
                <div class="info-row">
                  <span class="info-label">
                    <ha-icon icon="mdi:battery-80" class="info-icon battery-color"></ha-icon>
                    <span>SOC Forecast</span>
                  </span>
                  <span class="soc-badge"><b id="info-forecast-soc">-</b></span>
                </div>
                <div class="info-row" id="info-temp-row" style="display: none;">
                  <span class="info-label">
                    <ha-icon icon="mdi:thermometer" class="info-icon" style="color: #ff9800;"></ha-icon>
                    <span>Temp (Hist / Fcst / K)</span>
                  </span>
                  <b class="info-value">
                    <span id="info-temp-hist">--</span>
                    <span class="divider"> / </span>
                    <span id="info-temp-fcst">--</span>
                    <span class="divider"> / </span>
                    <span id="info-temp-factor" style="color: #03a9f4;">1.00x</span>
                  </b>
                </div>
                <div class="reason-box">
                  <ha-icon icon="mdi:information-outline" class="reason-icon"></ha-icon>
                  <span id="info-reason">-</span>
                </div>
              </div>
              <div class="form-group">
                <span class="form-label">Mode Override</span>
                <select id="modal-mode" onchange="this.getRootNode().host._onModeChange(this.value)">
                  <option value="grid_charge">Grid Charge</option>
                  <option value="discharge">Discharge</option>
                  <option value="self_consume">Self Consume</option>
                  <option value="idle">Idle</option>
                  <option value="sale_pv">Normal</option>
                  <option value="sale_pv_no_bat">PV Export</option>
                  <option value="stop_sale">Stop Sale</option>
                  <option value="no_pv_sale_no_bat">Wait</option>
                </select>
                <div class="soc-slider-group" id="soc-slider-group">
                  <div class="soc-slider-label-row">
                    <span class="form-label" style="margin:0">Target SOC</span>
                    <span class="soc-slider-val" id="soc-slider-val">80%</span>
                  </div>
                  <input type="range" id="soc-slider" min="10" max="100" step="0.5" value="80"
                    oninput="this.getRootNode().host._onSocSliderInput(this.value)">
                </div>
              </div>
            </div>
            <div class="modal-footer">
              <button class="btn btn-clear" onclick="this.getRootNode().host._clearOverride()">Reset to AI</button>
              <button class="btn btn-save" onclick="this.getRootNode().host._saveOverride()">Save Changes</button>
            </div>
          </div>
        </div>
        <div id="v-tag" class="version-tag">v0.3.35</div>
      </ha-card>
    `;

    // Tab switching
    const planBtn = this.shadowRoot.getElementById('tab-plan-btn');
    const statsBtn = this.shadowRoot.getElementById('tab-stats-btn');
    const planView = this.shadowRoot.getElementById('plan-view');
    const statsView = this.shadowRoot.getElementById('stats-view');

    if (planBtn && statsBtn && planView && statsView) {
      planBtn.addEventListener('click', () => {
        this._activeTab = 'plan';
        planBtn.classList.add('active');
        statsBtn.classList.remove('active');
        planView.classList.remove('hidden');
        statsView.classList.add('hidden');
        this._updateUI();
      });
      statsBtn.addEventListener('click', () => {
        this._activeTab = 'stats';
        statsBtn.classList.add('active');
        planBtn.classList.remove('active');
        statsView.classList.remove('hidden');
        planView.classList.add('hidden');
        this._fetchHistoryData();
        this._updateUI();
      });
    }

    // Day dropdown
    const daySelect = this.shadowRoot.getElementById('day-select');
    if (daySelect) {
      daySelect.addEventListener('change', (e) => {
        this._userSelectedDay = true;
        this._selectedDay = e.target.value;
        // Reset cache key so chart redraws immediately
        const container = this.shadowRoot.getElementById('chart-svg-container');
        if (container) container._lastStatsKey = null;
        this._updateUI();
      });
    }

    this._initialized = true;
  }

  _updateContent() {
    if (!this._hass || !this._config) return;
    this._updateUI();
  }

  _updateUI() {
    const entityId = this._resolveConfigValue('entity', 'sensor.scheduler');
    if (!entityId) return;
    const stateObj = this._hass.states[entityId];
    if (!stateObj) return;

    const attrs = stateObj.attributes;
    const plan = attrs.current_plan || [];
    
    // Get battery SOC
    const soc = attrs.battery_soc !== undefined ? attrs.battery_soc : 0;
    const socEntity = this._resolveConfigValue(
      'battery_soc_entity',
      this._resolveConfigValue(
        'battery_entity',
        this._resolveConfigValue(
          'soc_entity',
          attrs.battery_soc_entity || attrs.bat_soc_entity || null
        )
      )
    );

    // Update Battery SOC Hero
    const socColor = this._getBatteryColor(soc);
    const socHero = this.shadowRoot.getElementById('soc-hero');
    if (socHero) {
      socHero.style.borderColor = socColor;
      socHero.style.boxShadow = `0 6px 20px ${socColor}22`;
      if (socEntity) {
        socHero.setAttribute('data-entity', socEntity);
      }
    }
    const socVal = this.shadowRoot.getElementById('soc-val');
    if (socVal) {
      socVal.innerText = Math.round(soc) + '%';
      socVal.style.color = socColor;
    }

    // Profit / Estimated Value Hero
    const profitHero = this.shadowRoot.getElementById('profit-hero');
    let profitEntity = this._resolveConfigValue(
      'profit_entity',
      attrs.profit_entity || (this._hass.states['sensor.today_profit'] ? 'sensor.today_profit' : null)
    );
    
    let pValRaw = null;
    let pUnit = ' PLN';
    let pLabelText = this._config.profit_label || 'Est. Value';
    
    if (profitEntity && this._hass.states[profitEntity] && profitEntity !== 'sensor.dp') {
      const pState = this._hass.states[profitEntity];
      pValRaw = parseFloat(pState.state) || 0;
      pUnit = pState.attributes.unit_of_measurement || '';
    } else {
      const dpState = this._hass.states['sensor.dp'];
      if (dpState && dpState.attributes && dpState.attributes.stats) {
        pValRaw = dpState.attributes.stats.best_value;
      }
      if (!profitEntity && this._hass.states['sensor.today_profit']) {
        profitEntity = 'sensor.today_profit';
      } else if (!profitEntity && this._hass.states['sensor.dp']) {
        profitEntity = 'sensor.dp';
      }
    }
    
    if (pValRaw !== null && pValRaw !== undefined) {
      const pColor = pValRaw >= 0 ? '#4caf50' : '#f44336';
      if (socHero) socHero.style.gridColumn = 'span 1';
      if (profitHero) {
        profitHero.style.display = 'flex';
        if (profitEntity) {
          profitHero.setAttribute('data-entity', profitEntity);
        } else {
          profitHero.removeAttribute('data-entity');
        }
        profitHero.style.borderColor = pColor;
        profitHero.style.boxShadow = `0 6px 20px ${pColor}22`;
      }
      const pLabel = this.shadowRoot.getElementById('profit-label');
      if (pLabel) pLabel.innerText = pLabelText;
      const pValEl = this.shadowRoot.getElementById('profit-val');
      if (pValEl) {
        pValEl.innerText = pValRaw.toFixed(2) + pUnit;
        pValEl.style.color = pColor;
      }
    } else if (profitHero) {
      profitHero.style.display = 'none';
      if (socHero) socHero.style.gridColumn = 'span 2';
    }

    const vTag = this.shadowRoot.getElementById('v-tag');
    if (vTag) vTag.innerText = attrs.version || '0.1.1';

    // Degradation/Value card
    const projM = this.shadowRoot.getElementById('proj-morning');
    if (projM) {
      const dpState = this._hass.states['sensor.dp'];
      if (dpState && dpState.attributes && dpState.attributes.stats) {
        const stats = dpState.attributes.stats;
        projM.innerText = (stats.terminal_value_per_kwh || 0).toFixed(4) + ' PLN/kWh';
        projM.style.color = '#03a9f4';
      } else {
        projM.innerText = '--';
        projM.style.color = 'white';
      }
    }

    // Update Optimization Diagnostic details in Statistics tab
    const dpState = this._hass.states['sensor.dp'];
    const calcTimeEl = this.shadowRoot.getElementById('dp-calc-time');
    const calcDurEl = this.shadowRoot.getElementById('dp-calc-duration');
    if (calcTimeEl && calcDurEl) {
      if (dpState && dpState.attributes) {
        const lastCalc = dpState.attributes.last_calculation;
        const calcDur = dpState.attributes.calculation_duration;

        if (lastCalc) {
          const date = new Date(lastCalc);
          if (isNaN(date.getTime())) {
            calcTimeEl.innerText = '--';
          } else {
            const pad = (num) => String(num).padStart(2, '0');
            calcTimeEl.innerText = `${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())} ${pad(date.getDate())}.${pad(date.getMonth() + 1)}.${date.getFullYear()}`;
          }
        } else {
          calcTimeEl.innerText = '--';
        }

        if (calcDur !== undefined && calcDur !== null) {
          calcDurEl.innerText = `${parseFloat(calcDur).toFixed(3)} сек`;
        } else {
          calcDurEl.innerText = '--';
        }
      } else {
        calcTimeEl.innerText = '--';
        calcDurEl.innerText = '--';
      }
    }

    // Update Solar Correction Factor details in Statistics tab
    const pvTodayState = this._hass.states['sensor.pv_forecast_today'];
    const currFactorEl = this.shadowRoot.getElementById('solar-curr-factor');
    const avgFactorEl = this.shadowRoot.getElementById('solar-avg-factor');
    if (currFactorEl && avgFactorEl) {
      if (pvTodayState && pvTodayState.attributes) {
        const currFactor = pvTodayState.attributes.factor_today;
        const history = pvTodayState.attributes.factor_history || [];

        if (currFactor !== undefined && currFactor !== null) {
          currFactorEl.innerText = parseFloat(currFactor).toFixed(3);
        } else {
          currFactorEl.innerText = '--';
        }

        if (history.length > 0) {
          const sum = history.reduce((a, b) => a + b, 0);
          const avg = sum / history.length;
          avgFactorEl.innerText = avg.toFixed(3);
        } else {
          avgFactorEl.innerText = '1.000';
        }
      } else {
        currFactorEl.innerText = '--';
        avgFactorEl.innerText = '--';
      }
    }

    this._setupTemplateSubscriptions();
    this._updateExtraIndicators();

    // Vacation Banner
    const gridOutageBanner = this.shadowRoot.getElementById('grid-outage-banner');
      if (gridOutageBanner) {
        const isOffgrid = attrs.offgrid_active || attrs.grid_outage || attrs.grid_status === 'offline';
        if (isOffgrid) {
          gridOutageBanner.classList.remove('hidden');
          const statusBadge = this.shadowRoot.getElementById('status-badge');
          if (statusBadge) {
            statusBadge.textContent = 'OFFGRID';
            statusBadge.classList.add('badge-outage');
          }
        } else {
          gridOutageBanner.classList.add('hidden');
          const statusBadge = this.shadowRoot.getElementById('status-badge');
          if (statusBadge) {
            statusBadge.classList.remove('badge-outage');
          }
        }
      }
      const vacationBanner = this.shadowRoot.getElementById('vacation-banner');
    const isVacation = attrs.vacation_mode === true || (dpState && dpState.attributes && dpState.attributes.vacation_mode === true);
    if (vacationBanner) {
      if (isVacation) {
        vacationBanner.classList.remove('hidden');
      } else {
        vacationBanner.classList.add('hidden');
      }
    }

    // Status Badge
    const badge = this.shadowRoot.getElementById('status-badge');
    if (badge) {
      const isOffgrid = attrs.offgrid_active || attrs.grid_outage || attrs.grid_status === 'offline';
      if (isOffgrid) {
        badge.innerText = 'OFFGRID';
        badge.classList.add('badge-outage');
        badge.style.color = '#ff3b30';
        badge.style.borderColor = '#ff3b30';
      } else {
        badge.classList.remove('badge-outage');
        const currentVal = stateObj.state;
        const modeLabel = MODE_LABELS[currentVal] || (currentVal ? currentVal.toUpperCase() : 'UNKNOWN');
        badge.innerText = modeLabel;
        const color = MODE_COLORS[currentVal] || MODE_COLORS.default;
        badge.style.color = color;
        badge.style.borderColor = color;
      }
    }

    // Convert current_plan to hourlyData dictionary mapping
    const hourlyData = {};
    plan.forEach(slot => {
      const key = `${slot.date} ${String(slot.hour).padStart(2, '0')}:00`;
      const isManual = attrs.overrides &&
                       attrs.overrides[slot.date] &&
                       (attrs.overrides[slot.date][slot.hour] !== undefined ||
                        attrs.overrides[slot.date][String(slot.hour)] !== undefined);
      const rawOverride = isManual
        ? (attrs.overrides[slot.date][String(slot.hour)] ?? attrs.overrides[slot.date][slot.hour])
        : null;
      // Parse override action part (may be "action:target_soc")
      const overrideAction = rawOverride ? rawOverride.split(':')[0] : null;
      hourlyData[key] = {
        mode: overrideAction || slot.physical_mode || slot.action || 'idle',
        buy_price: slot.buy_price,
        sell_price: slot.sell_price,
        gen: slot.pv_kwh,
        load: slot.consumption_kwh,
        boiler: slot.planned_boiler_kwh || 0.0,
        soc: slot.soc,
        power: (slot.power_w / 1000).toFixed(2),
        amps: slot.current_a,
        is_manual: isManual
      };
    });

    if (this._activeTab === 'plan') {
      this._renderTimeline(hourlyData);
    } else if (this._activeTab === 'stats') {
      this._fetchHistoryData();
      this._drawHistoryChart();
      this._drawStatsChart();
      this._drawSolarChart();
      this._drawPriceChart();
    }
  }

  _updateExtraIndicators() {
    const container = this.shadowRoot.getElementById('stats-container');
    if (!container || !this._hass) return;

    const extras = this._config.extra_indicators || [];

    // Remove any card with class "extra-indicator-card" whose index is >= extras.length
    Array.from(container.querySelectorAll('.extra-indicator-card')).forEach(card => {
      const idx = parseInt(card.getAttribute('data-index'), 10);
      if (isNaN(idx) || idx >= extras.length) {
        card.remove();
      }
    });

    // Update or create cards for each extra indicator
    extras.forEach((item, idx) => {
      let card = container.querySelector(`.extra-indicator-card[data-index="${idx}"]`);
      if (!card) {
        card = document.createElement('div');
        card.className = 'stat-card extra-indicator-card';
        card.setAttribute('data-index', idx);
        card.innerHTML = `<span class="stat-label"></span><div class="stat-value"></div>`;
        container.appendChild(card);
      }

      // Determine label and value
      let newLabel = item.name || 'Sensor';
      let newVal = '--';

      if (item.template) {
        if (this._templateSubs && this._templateSubs[idx]) {
          newVal = this._templateSubs[idx].value;
        }
        card.onclick = item.entity ? () => this._handleMoreInfo(item.entity) : null;
        card.style.cursor = item.entity ? 'pointer' : 'default';
      } else if (item.entity) {
        const stateObj = this._hass.states[item.entity];
        if (stateObj) {
          if (!item.name) {
            newLabel = stateObj.attributes.friendly_name || item.entity;
          }
          newVal = `${stateObj.state} ${stateObj.attributes.unit_of_measurement || ''}`;
        }
        card.onclick = () => this._handleMoreInfo(item.entity);
        card.style.cursor = 'pointer';
      }

      const label = card.querySelector('.stat-label');
      const value = card.querySelector('.stat-value');

      if (label && label.innerText !== newLabel) label.innerText = newLabel;
      if (value && value.innerText !== newVal) value.innerText = newVal;
    });
  }

  _setupTemplateSubscriptions() {
    if (!this._hass || !this._hass.connection || !this._config) return;
    
    if (!this._templateSubs) {
      this._templateSubs = {};
    }

    const extras = this._config.extra_indicators || [];
    const currentTemplates = {};

    extras.forEach((item, idx) => {
      if (item.template) {
        currentTemplates[idx] = item.template;
      }
    });

    // Unsubscribe from any template indices that are no longer present or have changed
    Object.keys(this._templateSubs).forEach(idx => {
      if (currentTemplates[idx] !== this._templateSubs[idx].template) {
        if (typeof this._templateSubs[idx].unsub === 'function') {
          try {
            this._templateSubs[idx].unsub();
          } catch (e) {
            console.error('[EmsCard] Error unsubscribing template:', e);
          }
        }
        delete this._templateSubs[idx];
      }
    });

    // Subscribe to new or changed templates
    Object.keys(currentTemplates).forEach(idx => {
      const templateStr = currentTemplates[idx];
      if (!this._templateSubs[idx]) {
        this._templateSubs[idx] = {
          template: templateStr,
          value: '--',
          unsub: null
        };

        const callback = (msg) => {
          if (msg && msg.result !== undefined) {
            this._templateSubs[idx].value = msg.result;
            // Trigger UI update to show the new value
            this._updateExtraIndicators();
          }
        };

        this._hass.connection.subscribeMessage(callback, {
          type: 'render_template',
          template: templateStr
        }).then(unsub => {
          if (this._templateSubs[idx]) {
            this._templateSubs[idx].unsub = unsub;
          } else {
            unsub();
          }
        }).catch(err => {
          console.warn('[EmsCard] Template subscription failed:', templateStr, err);
          if (this._templateSubs[idx]) {
            this._templateSubs[idx].value = 'Template Error';
            this._updateExtraIndicators();
          }
        });
      }
    });
  }

  _cleanupTemplateSubscriptions() {
    if (this._templateSubs) {
      Object.keys(this._templateSubs).forEach(idx => {
        if (typeof this._templateSubs[idx].unsub === 'function') {
          try {
            this._templateSubs[idx].unsub();
          } catch (e) {
            // ignore
          }
        }
      });
      this._templateSubs = {};
    }
  }

  _renderTimeline(data) {
    const container = this.shadowRoot.getElementById('timeline-container');
    if (!container) return;

    const sortedKeys = Object.keys(data).sort();
    if (sortedKeys.length === 0) {
      container.innerHTML = '<div style="text-align:center; padding:20px; opacity:0.5;">No schedule data available</div>';
      return;
    }

    const dates = Array.from(new Set(sortedKeys.map(k => k.split(' ')[0]))).sort();
    const todayStr = dates[0];
    const tomorrowStr = dates[1] || '';

    // Read tomorrow prices availability flag from sensor.scheduler attributes or plan data
    const entityId = this._resolveConfigValue('entity', 'sensor.scheduler');
    const stateObj = entityId ? this._hass.states[entityId] : null;
    const hasTomorrowInPlan = tomorrowStr ? sortedKeys.some(k => k.startsWith(tomorrowStr) && (data[k].buy_price > 0 || data[k].sell_price > 0)) : false;
    const tomorrowPricesAvailable = (stateObj && stateObj.attributes && stateObj.attributes.tomorrow_prices_available === true) || hasTomorrowInPlan;

    const todaySource = (stateObj && stateObj.attributes && stateObj.attributes.today_prices_source) || 'pstryk';
    const tomorrowSource = (stateObj && stateObj.attributes && stateObj.attributes.tomorrow_prices_source) || 'none';
    const todayIsPradcast = (todaySource === 'pradcast_forecast') || (stateObj && stateObj.attributes && stateObj.attributes.today_is_forecast === true);
    const tomorrowIsPradcast = (tomorrowSource === 'pradcast_forecast') || (stateObj && stateObj.attributes && stateObj.attributes.tomorrow_is_forecast === true);

    const hexToRgba = (hex, alpha) => {
      const r = parseInt(hex.slice(1, 3), 16);
      const g = parseInt(hex.slice(3, 5), 16);
      const b = parseInt(hex.slice(5, 7), 16);
      return `rgba(${r}, ${g}, ${b}, ${alpha})`;
    };

    const currentKeysStr = sortedKeys.join(',');
    const overridesStr = JSON.stringify(
      Object.fromEntries(sortedKeys.map(k => [k, data[k].mode + (data[k].is_manual ? '*' : '')]))
    );
    const fullCacheKey = currentKeysStr + '|' + overridesStr + '|tmr=' + tomorrowPricesAvailable + '|src=' + todaySource + ',' + tomorrowSource;
    if (container._lastKeys !== fullCacheKey) {
      let html = '';
      let currentDayLabel = '';

      sortedKeys.forEach((key, idx) => {
        const slotDate = key.split(' ')[0];
        let label = 'TODAY';
        if (slotDate === tomorrowStr) {
          label = 'TOMORROW';
        } else if (slotDate !== todayStr) {
          label = slotDate;
        }

        // If this is a TOMORROW slot and prices are not yet available — skip entirely (no header, no cards)
        if (label === 'TOMORROW' && !tomorrowPricesAvailable) {
          return;
        }

        const hourData = data[key];

        if (label !== currentDayLabel) {
          if (currentDayLabel !== '') html += '</div>';
          let badgeHtml = '';
          if (label === 'TODAY' && todayIsPradcast) {
            badgeHtml = `<span class="forecast-badge" title="Рассчитано по прогнозу PradCast"><ha-icon icon="mdi:chart-line" style="--mdc-icon-size: 12px;"></ha-icon> PRADCAST</span>`;
          } else if (label === 'TOMORROW' && tomorrowIsPradcast) {
            badgeHtml = `<span class="forecast-badge" title="Рассчитано по прогнозу PradCast"><ha-icon icon="mdi:chart-line" style="--mdc-icon-size: 12px;"></ha-icon> PRADCAST</span>`;
          }
          html += `<div class="section-header"><span>${label}</span>${badgeHtml}</div><div class="timeline-grid">`;
          currentDayLabel = label;
        }

        const modeColor = MODE_COLORS[hourData.mode] || MODE_COLORS.default;
        const bgColor = hexToRgba(modeColor, 0.1);
        const isManual = hourData.is_manual;

        const displaySoc = hourData.soc;
        const socInfo = getSocInfo(displaySoc);

        html += `
          <div class="hour-bar ${idx === 0 ? 'active' : ''} ${isManual ? 'manual-glow' : ''}" data-ts="${key}" data-mode="${hourData.mode}" id="hb-${key.replace(/[: ]/g, '-')}">
            ${isManual ? `<ha-icon class="manual-indicator" icon="mdi:hand-back-right"></ha-icon>` : ''}
            <div class="bar-content" style="border-color: ${modeColor}; background-color: ${bgColor};">
              <div class="h-soc-top-left" style="color: ${socInfo.color};">
                <ha-icon icon="${socInfo.icon}"></ha-icon>
                <span class="h-soc-percent">${socInfo.percent ? socInfo.percent + '%' : ''}</span>
              </div>
              <ha-icon class="h-icon" style="color:${modeColor}" icon="${MODE_ICONS[hourData.mode] || MODE_ICONS.default}"></ha-icon>
              <span class="h-time">${key.split(' ')[1]}</span>
              <div class="h-prices">
                <span class="price-buy">${(hourData.buy_price ?? 0).toFixed(2)}</span>
                <span class="price-sell">${(hourData.sell_price ?? 0).toFixed(2)}</span>
              </div>
              <div class="h-mode" style="color:${modeColor}">${MODE_LABELS[hourData.mode] || hourData.mode}</div>
            </div>
          </div>
        `;
      });
      if (html !== '') html += '</div>';
      container.innerHTML = html;
      container._lastKeys = fullCacheKey;

      container.querySelectorAll('.hour-bar').forEach(bar => {
        bar.addEventListener('click', () => this._openModal(bar.getAttribute('data-ts'), bar.getAttribute('data-mode')));
      });
    } else {
      sortedKeys.forEach(key => {
        const hourData = data[key];
        const bar = container.querySelector(`#hb-${key.replace(/[: ]/g, '-')}`);
        if (!bar) return;

        const modeColor = MODE_COLORS[hourData.mode] || MODE_COLORS.default;
        const isManual = hourData.is_manual;
        const content = bar.querySelector('.bar-content');
        if (isManual) {
          bar.classList.add('manual-glow');
          if (!bar.querySelector('.manual-indicator')) {
            const ind = document.createElement('ha-icon');
            ind.className = 'manual-indicator';
            ind.setAttribute('icon', 'mdi:hand-back-right');
            bar.appendChild(ind);
          }
        } else {
          bar.classList.remove('manual-glow');
          const ind = bar.querySelector('.manual-indicator');
          if (ind) ind.remove();
        }

        const icon = bar.querySelector('.h-icon');
        const modeLabel = bar.querySelector('.h-mode');
        const buyPrice = bar.querySelector('.price-buy');
        const sellPrice = bar.querySelector('.price-sell');
        const priceContainer = bar.querySelector('.h-prices');
        const socContainer = bar.querySelector('.h-soc-top-left');

        if (content) {
          content.style.borderColor = modeColor;
          content.style.backgroundColor = hexToRgba(modeColor, 0.1);
        }
        if (icon) {
          icon.style.color = modeColor;
          icon.setAttribute('icon', MODE_ICONS[hourData.mode] || MODE_ICONS.default);
        }
        if (modeLabel) {
          modeLabel.style.color = modeColor;
          modeLabel.innerText = MODE_LABELS[hourData.mode] || hourData.mode;
        }

        if (socContainer) {
          const displaySoc = hourData.soc;
          const socInfo = getSocInfo(displaySoc);
          socContainer.style.color = socInfo.color;
          const socIcon = socContainer.querySelector('ha-icon');
          if (socIcon) socIcon.icon = socInfo.icon;
          const socPercent = socContainer.querySelector('.h-soc-percent');
          if (socPercent) socPercent.innerText = socInfo.percent ? `${socInfo.percent}%` : '';
        }
        if (priceContainer) {
          priceContainer.style.display = 'flex';
          if (buyPrice) buyPrice.innerText = (hourData.buy_price ?? 0).toFixed(2);
          if (sellPrice) sellPrice.innerText = (hourData.sell_price ?? 0).toFixed(2);
        }
        bar.setAttribute('data-mode', hourData.mode);
      });
    }
  }

  _drawStatsChart() {
    try {
      if (!this._hass) return;

    const consumptionEntityId = this._consumptionEntityId;
    const consumptionState = this._hass.states[consumptionEntityId];

    let actual = Array(24).fill(0);
    let average = Array(24).fill(0);
    let boilerAverage = Array(24).fill(0);

    if (consumptionState && consumptionState.attributes) {
      const attrs = consumptionState.attributes;

      if (!this._userSelectedDay && attrs.configured_profile_mode) {
        const modeMap = { p50: 'p50_today', p85: 'p85_today', mean: 'today' };
        const defaultDay = modeMap[attrs.configured_profile_mode] || 'today';
        if (this._selectedDay !== defaultDay) {
          this._selectedDay = defaultDay;
          const daySelect = this.shadowRoot && this.shadowRoot.getElementById('day-select');
          if (daySelect) daySelect.value = defaultDay;
        }
      }

      // HA attributes can arrive as Proxy/Object — always convert to plain array
      const toArray = (val) => {
        if (!val) return null;
        if (Array.isArray(val)) return val;
        if (typeof val === 'object') return Object.values(val);
        return null;
      };

      const todayRaw = toArray(attrs.today);
      if (todayRaw) {
        actual = todayRaw.map(v => parseFloat(v) || 0);
      }

      const directProfiles = ['p50_today', 'p85_today', 'p50_workday', 'p85_workday', 'p50_weekend', 'p85_weekend'];
      const avgKey = directProfiles.includes(this._selectedDay)
        ? this._selectedDay
        : (this._selectedDay === 'today' ? 'average_today' : `average_${this._selectedDay}`);
      const avgRaw = toArray(attrs[avgKey]) || toArray(attrs.average_today);
      if (avgRaw) {
        average = avgRaw.map(v => parseFloat(v) || 0);
      }

      const boilerKey = (this._selectedDay === 'today' || directProfiles.includes(this._selectedDay)) ? 'boiler_average_today' : `boiler_average_${this._selectedDay}`;
      const boilerRaw = toArray(attrs[boilerKey]) || toArray(attrs.boiler_average_today);
      if (boilerRaw) {
        boilerAverage = boilerRaw.map(v => parseFloat(v) || 0);
      }

      console.debug('[EmsStats] actual (first 3):', actual.slice(0, 3), 'average (first 3):', average.slice(0, 3), 'entity:', consumptionEntityId);
    }

    // Normalize arrays to exactly 24 entries
    while (actual.length < 24) actual.push(0);
    actual = actual.slice(0, 24);
    while (average.length < 24) average.push(0);
    average = average.slice(0, 24);
    while (boilerAverage.length < 24) boilerAverage.push(0);
    boilerAverage = boilerAverage.slice(0, 24);

    const netAverage = average.map((avgVal, idx) => Math.max(0, avgVal - (boilerAverage[idx] || 0)));

    const container = this.shadowRoot.getElementById('chart-svg-container');
    if (!container) return;

    // Cache key guard
    const statsKey = [this._selectedDay, actual.join(','), average.join(','), boilerAverage.join(',')].join('|');
    if (container._lastStatsKey === statsKey) return;
    container._lastStatsKey = statsKey;

    // Safe max scale: never 0
    const maxVal = Math.max(1.0, ...actual, ...average);

    // Chart dimensions
    const W = 540, H = 260;
    const padL = 42, padR = 12, padT = 18, padB = 38;
    const chartW = W - padL - padR;
    const chartH = H - padT - padB;
    const barW = Math.floor(chartW / 24) - 2;
    const barSpacing = Math.floor(chartW / 24);

    // Grid lines + Y labels
    let gridHtml = '';
    const gridCount = 4;
    for (let i = 0; i <= gridCount; i++) {
      const frac = i / gridCount;
      const val = maxVal * frac;
      const y = padT + chartH - chartH * frac;
      gridHtml += `<line x1="${padL}" y1="${y.toFixed(1)}" x2="${W - padR}" y2="${y.toFixed(1)}" stroke="rgba(255,255,255,0.05)" stroke-width="1"/>`;
      gridHtml += `<text x="${padL - 4}" y="${(y + 3).toFixed(1)}" fill="rgba(255,255,255,0.35)" font-size="8" text-anchor="end" font-weight="700">${val.toFixed(1)}</text>`;
    }

    // X axis labels (every 3 hours)
    let xLabelsHtml = '';
    for (let i = 0; i < 24; i += 3) {
      const x = padL + i * barSpacing + barSpacing / 2;
      xLabelsHtml += `<text x="${x.toFixed(1)}" y="${H - padB + 13}" fill="rgba(255,255,255,0.4)" font-size="8" text-anchor="middle" font-weight="700">${String(i).padStart(2,'0')}:00</text>`;
    }

    // Bars (actual today)
    let barsHtml = '<defs><linearGradient id="bar-grad" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="#03a9f4" stop-opacity="0.85"/><stop offset="100%" stop-color="#03a9f4" stop-opacity="0.08"/></linearGradient></defs>';
    for (let i = 0; i < 24; i++) {
      const val = actual[i];
      const bh = (val / maxVal) * chartH;
      const x = padL + i * barSpacing + (barSpacing - barW) / 2;
      const y = padT + chartH - bh;
      if (bh > 0.5) {
        barsHtml += `<rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${barW}" height="${bh.toFixed(1)}" fill="url(#bar-grad)" rx="3" ry="3"/>`;
      }
    }

    // Average profile line
    let points = [];
    for (let i = 0; i < 24; i++) {
      const x = padL + i * barSpacing + barSpacing / 2;
      const y = padT + chartH - (average[i] / maxVal) * chartH;
      points.push(`${x.toFixed(1)},${y.toFixed(1)}`);
    }
    const linePath = `M ${points.join(' L ')}`;

    // Dot markers on average line
    let dotsHtml = '';
    for (let i = 0; i < 24; i++) {
      const x = padL + i * barSpacing + barSpacing / 2;
      const y = padT + chartH - (average[i] / maxVal) * chartH;
      dotsHtml += `<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="2.5" fill="#ffe082" stroke="rgba(0,0,0,0.5)" stroke-width="1"/>`;
    }

    // Net average profile line (no boiler)
    let netPoints = [];
    for (let i = 0; i < 24; i++) {
      const x = padL + i * barSpacing + barSpacing / 2;
      const y = padT + chartH - (netAverage[i] / maxVal) * chartH;
      netPoints.push(`${x.toFixed(1)},${y.toFixed(1)}`);
    }
    const netLinePath = `M ${netPoints.join(' L ')}`;

    // Dot markers on net average line
    let netDotsHtml = '';
    for (let i = 0; i < 24; i++) {
      const x = padL + i * barSpacing + barSpacing / 2;
      const y = padT + chartH - (netAverage[i] / maxVal) * chartH;
      netDotsHtml += `<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="2.0" fill="#26a69a" stroke="rgba(0,0,0,0.5)" stroke-width="1"/>`;
    }

    // Invisible hover zones
    let hoverHtml = '';
    for (let i = 0; i < 24; i++) {
      const x = padL + i * barSpacing;
      const actVal = actual[i].toFixed(2);
      const avgVal = average[i].toFixed(2);
      const netVal = netAverage[i].toFixed(2);
      const hourStr = String(i).padStart(2, '0') + ':00';
      const centerX = padL + i * barSpacing + barSpacing / 2;
      hoverHtml += `<rect class="hov" x="${x.toFixed(1)}" y="${padT}" width="${barSpacing}" height="${chartH}" fill="transparent" data-hour="${hourStr}" data-act="${actVal}" data-avg="${avgVal}" data-net="${netVal}" data-x="${centerX.toFixed(1)}" style="cursor:crosshair"/>`;
    }

    container.innerHTML = `
      <svg viewBox="0 0 ${W} ${H}" style="width:100%;height:auto;display:block;overflow:visible;">
        <!-- Grid -->
        ${gridHtml}
        <!-- X axis -->
        <line x1="${padL}" y1="${padT + chartH}" x2="${W - padR}" y2="${padT + chartH}" stroke="rgba(255,255,255,0.15)" stroke-width="1"/>
        ${xLabelsHtml}
        <!-- Hover Line -->
        <line class="hover-line" x1="0" y1="${padT}" x2="0" y2="${padT + chartH}" stroke="rgba(255, 255, 255, 0.3)" stroke-width="1.5" stroke-dasharray="3 3" style="opacity: 0; pointer-events: none; transition: opacity 0.1s;"/>
        <!-- Bars -->
        ${barsHtml}
        <!-- Average Line glow -->
        <filter id="line-glow"><feGaussianBlur stdDeviation="2.5" result="b"/><feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge></filter>
        <path d="${linePath}" fill="none" stroke="#ffe082" stroke-width="2.5" stroke-linejoin="round" stroke-linecap="round" filter="url(#line-glow)"/>
        <!-- Net Average Line (no boiler) -->
        <path d="${netLinePath}" fill="none" stroke="#26a69a" stroke-width="2" stroke-linejoin="round" stroke-linecap="round" stroke-dasharray="4 2"/>
        <!-- Dots -->
        ${dotsHtml}
        ${netDotsHtml}
        <!-- Hover Zones -->
        ${hoverHtml}
      </svg>
    `;

    // Tooltip logic
    const tooltip = this.shadowRoot.getElementById('chart-tooltip');
    if (!tooltip) return;

    container.querySelectorAll('.hov').forEach(zone => {
      zone.addEventListener('mousemove', (e) => {
        const hour = zone.getAttribute('data-hour');
        const act = zone.getAttribute('data-act');
        const avg = zone.getAttribute('data-avg');
        const net = zone.getAttribute('data-net');
        tooltip.innerHTML = `
          <div class="tooltip-hour">${hour}</div>
          <div class="tooltip-row">
            <span class="tooltip-label">Actual:</span>
            <span class="tooltip-val" style="color:#03a9f4">${act} kWh</span>
          </div>
          <div class="tooltip-row">
            <span class="tooltip-label">Avg Profile:</span>
            <span class="tooltip-val" style="color:#ffe082">${avg} kWh</span>
          </div>
          <div class="tooltip-row">
            <span class="tooltip-label">Avg (no Boiler):</span>
            <span class="tooltip-val" style="color:#26a69a">${net} kWh</span>
          </div>
        `;
        const chartContainer = zone.closest('.chart-container');
        if (chartContainer) {
          const rect = chartContainer.getBoundingClientRect();
          let left = e.clientX - rect.left + 16;
          let top = e.clientY - rect.top - 80;
          if (left + 160 > rect.width) left = e.clientX - rect.left - 170;
          if (top < 0) top = e.clientY - rect.top + 16;
          tooltip.style.left = `${left}px`;
          tooltip.style.top = `${top}px`;
        }
        tooltip.style.opacity = '1';

        const xPos = zone.getAttribute('data-x');
        const hoverLine = container.querySelector('.hover-line');
        if (hoverLine && hoverLine.getAttribute('x1') !== xPos) {
          hoverLine.setAttribute('x1', xPos);
          hoverLine.setAttribute('x2', xPos);
          hoverLine.style.opacity = '1';
        }
      });
      zone.addEventListener('mouseleave', () => { 
        tooltip.style.opacity = '0'; 
        const hoverLine = container.querySelector('.hover-line');
        if (hoverLine) {
          hoverLine.style.opacity = '0';
        }
      });
    });
    } catch (err) {
      console.error('[EmsCard] Error drawing stats chart:', err);
      const container = this.shadowRoot.getElementById('chart-svg-container');
      if (container) {
        container.innerHTML = `<div style="text-align:center; padding:20px; color:#ef5350; font-size:0.9rem; opacity:0.8;">Error drawing stats chart: ${err.message}</div>`;
      }
    }
  }

  _fetchHistoryData() {
    if (this._historyData || this._fetchingHistory || !this._hass) return;
    this._fetchingHistory = true;
    
    this._hass.connection.sendMessagePromise({
      type: 'ems/get_history_30_days',
      entry_id: this._configEntryId || (this._config && this._config.entry_id)
    }).then(result => {
      this._historyData = result.days || {};
      this._batteryCapacity = result.capacity || 5.12;
      this._fetchingHistory = false;
      
      const select = this.shadowRoot.getElementById('history-day-select');
      if (select) {
        select.innerHTML = '';
        const dates = Object.keys(this._historyData).sort().reverse();
        dates.forEach(date => {
          const opt = document.createElement('option');
          opt.value = date;
          opt.innerText = date;
          select.appendChild(opt);
        });
        
        if (dates.length > 0) {
          this._selectedHistoryDate = dates[0];
          select.value = dates[0];
        }
        
        // Listener for change
        select.addEventListener('change', (e) => {
          this._selectedHistoryDate = e.target.value;
          this._drawHistoryChart();
        });
      }
      this._drawHistoryChart();
    }).catch(err => {
      console.warn('[EmsCard] Failed to fetch 30 days history:', err);
      this._fetchingHistory = false;
      this._historyData = {};
      const select = this.shadowRoot.getElementById('history-day-select');
      if (select) {
        select.innerHTML = '<option value="">Error loading data</option>';
      }
    });
  }

  _drawHistoryChart() {
    try {
      if (!this._historyData || !this._selectedHistoryDate) return;
      const dayData = this._historyData[this._selectedHistoryDate] || [];
    if (dayData.length === 0) return;

    // Get previous day data for SOC transition (to calculate discharge at hour 0)
    const dates = Object.keys(this._historyData).sort();
    const idx = dates.indexOf(this._selectedHistoryDate);
    const prevDayData = idx > 0 ? this._historyData[dates[idx - 1]] : null;

    const capacity = this._batteryCapacity || 5.12;
    
    // Arrays for data points
    const pv = [];
    const load = [];
    const imp = [];
    const exp = [];
    const soc = [];
    const buy = [];
    const sell = [];
    const batDisch = [];

    for (let h = 0; h < 24; h++) {
      const slot = dayData[h] || {};
      pv.push(slot.pv_kwh !== undefined && slot.pv_kwh !== null ? slot.pv_kwh : null);
      load.push(slot.load_kwh !== undefined && slot.load_kwh !== null ? slot.load_kwh : null);
      imp.push(slot.import_kwh !== undefined && slot.import_kwh !== null ? slot.import_kwh : null);
      exp.push(slot.export_kwh !== undefined && slot.export_kwh !== null ? slot.export_kwh : null);
      soc.push(slot.bat_soc !== undefined && slot.bat_soc !== null ? slot.bat_soc : null);
      buy.push(slot.price_buy !== undefined && slot.price_buy !== null ? slot.price_buy : null);
      sell.push(slot.price_sell !== undefined && slot.price_sell !== null ? slot.price_sell : null);

      // Battery discharge
      if (slot.bat_soc === null || slot.bat_soc === undefined) {
        batDisch.push(null);
      } else {
        const prevSoc = (h > 0)
          ? (dayData[h - 1] && dayData[h - 1].bat_soc !== undefined && dayData[h - 1].bat_soc !== null ? dayData[h - 1].bat_soc : slot.bat_soc)
          : (prevDayData && prevDayData[23] && prevDayData[23].bat_soc !== undefined && prevDayData[23].bat_soc !== null ? prevDayData[23].bat_soc : slot.bat_soc);
        
        const prevSocVal = prevSoc !== null && prevSoc !== undefined ? prevSoc : slot.bat_soc;
        const dis = Math.max(0.0, (prevSocVal - slot.bat_soc) / 100.0 * capacity);
        batDisch.push(dis);
      }
    }

    const container = this.shadowRoot.getElementById('history-chart-svg-container');
    if (!container) return;

    // Find scales (filtering out null/undefined values to avoid NaN from Math.max)
    const cleanPv = pv.filter(v => v !== null && v !== undefined);
    const cleanLoad = load.filter(v => v !== null && v !== undefined);
    const cleanImp = imp.filter(v => v !== null && v !== undefined);
    const cleanExp = exp.filter(v => v !== null && v !== undefined);
    const cleanBat = batDisch.filter(v => v !== null && v !== undefined);
    const cleanBuy = buy.filter(v => v !== null && v !== undefined);
    const cleanSell = sell.filter(v => v !== null && v !== undefined);

    const maxEnergy = Math.max(1.0, ...cleanPv, ...cleanLoad, ...cleanImp, ...cleanExp, ...cleanBat);
    const maxPrice = Math.max(1.0, ...cleanBuy, ...cleanSell);

    // Dimensions
    const W = 540, H = 280;
    const padL = 42, padR = 42, padT = 20, padB = 38;
    const chartW = W - padL - padR;
    const chartH = H - padT - padB;
    const chartCenterY = padT + chartH / 2;
    const barSpacing = chartW / 24;
    const barW = 14.0; // single wide column width

    // Grid lines
    let gridHtml = '';
    const gridLevels = [1, 0.5, 0, -0.5, -1];
    gridLevels.forEach(lvl => {
      const y = chartCenterY - lvl * (chartH / 2);
      const val = lvl * maxEnergy;
      gridHtml += `<line x1="${padL}" y1="${y.toFixed(1)}" x2="${W - padR}" y2="${y.toFixed(1)}" stroke="rgba(255,255,255,0.05)" stroke-width="1"/>`;
      gridHtml += `<text x="${padL - 4}" y="${(y + 3).toFixed(1)}" fill="rgba(255,255,255,0.35)" font-size="8" text-anchor="end" font-weight="700">${val.toFixed(1)}</text>`;
    });

    // Right Y labels (SOC 0-100%)
    const rightLevels = [0, 25, 50, 75, 100];
    rightLevels.forEach(lvl => {
      const y = padT + chartH - (lvl / 100) * chartH;
      gridHtml += `<text x="${W - padR + 6}" y="${(y + 3).toFixed(1)}" fill="rgba(255,255,255,0.35)" font-size="8" text-anchor="start" font-weight="700">${lvl}%</text>`;
    });

    // X Labels
    let xLabelsHtml = '';
    for (let i = 0; i < 24; i += 3) {
      const x = padL + i * barSpacing + barSpacing / 2;
      xLabelsHtml += `<text x="${x.toFixed(1)}" y="${H - padB + 13}" fill="rgba(255,255,255,0.4)" font-size="8" text-anchor="middle" font-weight="700">${String(i).padStart(2,'0')}:00</text>`;
    }

    // Bars
    let barsHtml = `
      <defs>
        <!-- PV Gradient (goes up, so top is 0%, bottom 100%) -->
        <linearGradient id="pv-grad-${this._cardId}" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stop-color="#ffd54f" stop-opacity="0.95"/>
          <stop offset="100%" stop-color="#ff8f00" stop-opacity="0.45"/>
        </linearGradient>
        <!-- Import Gradient (goes up, so top is 0%, bottom 100%) -->
        <linearGradient id="import-grad-${this._cardId}" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stop-color="#40c4ff" stop-opacity="0.95"/>
          <stop offset="100%" stop-color="#0091ea" stop-opacity="0.45"/>
        </linearGradient>
        <!-- Export Gradient (goes down, so top is 0-line at 0%, bottom is peak at 100%) -->
        <linearGradient id="export-grad-${this._cardId}" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stop-color="#ff1744" stop-opacity="0.45"/>
          <stop offset="100%" stop-color="#d50000" stop-opacity="0.95"/>
        </linearGradient>
      </defs>
    `;
    for (let i = 0; i < dayData.length; i++) {
      const xSlot = padL + i * barSpacing + (barSpacing - barW) / 2;
      
      const pvVal = pv[i];
      const impVal = imp[i];
      const expVal = exp[i];

      const pvH = pvVal !== null && pvVal !== undefined ? (pvVal / maxEnergy) * (chartH / 2) : 0;
      const impH = impVal !== null && impVal !== undefined ? (impVal / maxEnergy) * (chartH / 2) : 0;
      const expH = expVal !== null && expVal !== undefined ? (expVal / maxEnergy) * (chartH / 2) : 0;

      // PV Gen (yellow, going up)
      if (pvH > 1.2) {
        barsHtml += `<rect x="${xSlot.toFixed(1)}" y="${(chartCenterY - pvH).toFixed(1)}" width="${barW}" height="${pvH.toFixed(1)}" fill="url(#pv-grad-${this._cardId})" rx="2" ry="2" opacity="0.75"/>`;
      }

      // Import (blue, going up - overlays on top of PV Gen at same coordinate)
      if (impH > 1.2) {
        barsHtml += `<rect x="${xSlot.toFixed(1)}" y="${(chartCenterY - impH).toFixed(1)}" width="${barW}" height="${impH.toFixed(1)}" fill="url(#import-grad-${this._cardId})" rx="2" ry="2" opacity="0.75"/>`;
      }

      // Export (red, going down from zero-line)
      if (expH > 1.2) {
        barsHtml += `<rect x="${xSlot.toFixed(1)}" y="${chartCenterY.toFixed(1)}" width="${barW}" height="${expH.toFixed(1)}" fill="url(#export-grad-${this._cardId})" rx="2" ry="2" opacity="0.75"/>`;
      }
    }

    // Lines & Areas
    let loadPoints = [];
    let batPoints = [];
    let socPoints = [];
    let buyPoints = [];
    let sellPoints = [];

    for (let i = 0; i < dayData.length; i++) {
      const x = padL + i * barSpacing + barSpacing / 2;
      
      if (load[i] !== null && load[i] !== undefined) {
        const loadY = chartCenterY - (load[i] / maxEnergy) * (chartH / 2);
        loadPoints.push(`${x.toFixed(1)},${loadY.toFixed(1)}`);
      }
      if (batDisch[i] !== null && batDisch[i] !== undefined) {
        const batY = chartCenterY - (batDisch[i] / maxEnergy) * (chartH / 2);
        batPoints.push(`${x.toFixed(1)},${batY.toFixed(1)}`);
      }
      if (soc[i] !== null && soc[i] !== undefined) {
        const socY = padT + chartH - (soc[i] / 100.0) * chartH;
        socPoints.push(`${x.toFixed(1)},${socY.toFixed(1)}`);
      }
      if (buy[i] !== null && buy[i] !== undefined) {
        const buyY = padT + chartH - (buy[i] / maxPrice) * chartH;
        buyPoints.push(`${x.toFixed(1)},${buyY.toFixed(1)}`);
      }
      if (sell[i] !== null && sell[i] !== undefined) {
        const sellY = padT + chartH - (sell[i] / maxPrice) * chartH;
        sellPoints.push(`${x.toFixed(1)},${sellY.toFixed(1)}`);
      }
    }

    // Bat Area path (closed at the last valid battery discharge point to avoid area leaks)
    let areaPoints = [];
    if (batPoints.length > 0) {
      const lastPoint = batPoints[batPoints.length - 1];
      const lastX = lastPoint.split(',')[0];
      areaPoints = [`${(padL + barSpacing / 2).toFixed(1)},${chartCenterY}`]
        .concat(batPoints)
        .concat([`${lastX},${chartCenterY}`]);
    }

    // Hover zones
    let hoverHtml = '';
    for (let i = 0; i < dayData.length; i++) {
      const x = padL + i * barSpacing;
      const hourStr = String(i).padStart(2, '0') + ':00';
      const centerX = padL + i * barSpacing + barSpacing / 2;
      
      const pvStr = pv[i] !== null && pv[i] !== undefined ? pv[i].toFixed(2) : 'null';
      const impStr = imp[i] !== null && imp[i] !== undefined ? imp[i].toFixed(2) : 'null';
      const expStr = exp[i] !== null && exp[i] !== undefined ? exp[i].toFixed(2) : 'null';
      const loadStr = load[i] !== null && load[i] !== undefined ? load[i].toFixed(2) : 'null';
      const batStr = batDisch[i] !== null && batDisch[i] !== undefined ? batDisch[i].toFixed(2) : 'null';
      const socStr = soc[i] !== null && soc[i] !== undefined ? soc[i].toFixed(1) : 'null';
      const buyStr = buy[i] !== null && buy[i] !== undefined ? buy[i].toFixed(2) : 'null';
      const sellStr = sell[i] !== null && sell[i] !== undefined ? sell[i].toFixed(2) : 'null';

      hoverHtml += `
        <rect class="hov-history" x="${x.toFixed(1)}" y="${padT}" width="${barSpacing}" height="${chartH}" fill="transparent" 
          data-hour="${hourStr}" 
          data-pv="${pvStr}"
          data-imp="${impStr}"
          data-exp="${expStr}"
          data-load="${loadStr}"
          data-bat="${batStr}"
          data-soc="${socStr}"
          data-buy="${buyStr}"
          data-sell="${sellStr}"
          data-x="${centerX.toFixed(1)}" style="cursor:crosshair"/>
      `;
    }

    const stateObj = this._hass.states[this._resolveConfigValue('entity', 'sensor.scheduler')];
    const currency = (stateObj && stateObj.attributes && stateObj.attributes.unit_of_measurement) || 'PLN';

    container.innerHTML = `
      <svg viewBox="0 0 ${W} ${H}" style="width:100%;height:auto;display:block;overflow:visible;">
        ${gridHtml}
        <line x1="${padL}" y1="${chartCenterY}" x2="${W - padR}" y2="${chartCenterY}" stroke="rgba(255,255,255,0.25)" stroke-width="1.5"/>
        ${xLabelsHtml}
        <line class="history-hover-line" x1="0" y1="${padT}" x2="0" y2="${padT + chartH}" stroke="rgba(255, 255, 255, 0.3)" stroke-width="1.5" stroke-dasharray="3 3" style="opacity: 0; pointer-events: none;"/>
        ${barsHtml}
        
        <!-- Battery Discharge Area -->
        <polygon points="${areaPoints.join(' ')}" fill="rgba(38,166,154,0.15)"/>
        
        <!-- Curves -->
        <path d="M ${batPoints.join(' L ')}" fill="none" stroke="#26a69a" stroke-width="2"/>
        <path d="M ${loadPoints.join(' L ')}" fill="none" stroke="#ffa726" stroke-width="2.5"/>
        <path d="M ${socPoints.join(' L ')}" fill="none" stroke="#4dd0e1" stroke-width="1.5"/>
        <path d="M ${buyPoints.join(' L ')}" fill="none" stroke="#ff5252" stroke-width="1.5" stroke-dasharray="3 3"/>
        <path d="M ${sellPoints.join(' L ')}" fill="none" stroke="#4caf50" stroke-width="1.5" stroke-dasharray="3 3"/>
        
        ${hoverHtml}
      </svg>
    `;

    // Tooltip logic
    const tooltip = this.shadowRoot.getElementById('history-chart-tooltip');
    if (!tooltip) return;

    container.querySelectorAll('.hov-history').forEach(zone => {
      zone.addEventListener('mousemove', (e) => {
        const hour = zone.getAttribute('data-hour');
        const pvVal = zone.getAttribute('data-pv');
        const impVal = zone.getAttribute('data-imp');
        const expVal = zone.getAttribute('data-exp');
        const loadVal = zone.getAttribute('data-load');
        const batVal = zone.getAttribute('data-bat');
        const socVal = zone.getAttribute('data-soc');
        const buyVal = zone.getAttribute('data-buy');
        const sellVal = zone.getAttribute('data-sell');

        tooltip.innerHTML = `
          <div class="tooltip-hour">${hour}</div>
          <div class="tooltip-row"><span class="tooltip-label">PV Gen:</span><span class="tooltip-val" style="color:#ffd54f">${pvVal !== 'null' ? pvVal + ' kWh' : '--'}</span></div>
          <div class="tooltip-row"><span class="tooltip-label">Import:</span><span class="tooltip-val" style="color:#0288d1">${impVal !== 'null' ? impVal + ' kWh' : '--'}</span></div>
          <div class="tooltip-row"><span class="tooltip-label">Export:</span><span class="tooltip-val" style="color:#ef5350">${expVal !== 'null' ? expVal + ' kWh' : '--'}</span></div>
          <div class="tooltip-row"><span class="tooltip-label">House Load:</span><span class="tooltip-val" style="color:#ffa726">${loadVal !== 'null' ? loadVal + ' kWh' : '--'}</span></div>
          <div class="tooltip-row"><span class="tooltip-label">From Battery:</span><span class="tooltip-val" style="color:#26a69a">${batVal !== 'null' ? batVal + ' kWh' : '--'}</span></div>
          <div class="tooltip-row"><span class="tooltip-label">Battery SOC:</span><span class="tooltip-val" style="color:#4dd0e1">${socVal !== 'null' ? socVal + '%' : '--'}</span></div>
          <div class="tooltip-row"><span class="tooltip-label">Buy Price:</span><span class="tooltip-val" style="color:#ff5252">${buyVal !== 'null' ? buyVal + ' ' + currency : '--'}</span></div>
          <div class="tooltip-row"><span class="tooltip-label">Sell Price:</span><span class="tooltip-val" style="color:#4caf50">${sellVal !== 'null' ? sellVal + ' ' + currency : '--'}</span></div>
        `;
        const chartContainer = zone.closest('.chart-container');
        if (chartContainer) {
          const rect = chartContainer.getBoundingClientRect();
          let left = e.clientX - rect.left + 16;
          let top = e.clientY - rect.top - 140;
          if (left + 160 > rect.width) left = e.clientX - rect.left - 170;
          if (top < 0) top = e.clientY - rect.top + 16;
          tooltip.style.left = `${left}px`;
          tooltip.style.top = `${top}px`;
        }
        tooltip.style.opacity = '1';

        const xPos = zone.getAttribute('data-x');
        const hoverLine = container.querySelector('.history-hover-line');
        if (hoverLine) {
          hoverLine.setAttribute('x1', xPos);
          hoverLine.setAttribute('x2', xPos);
          hoverLine.style.opacity = '1';
        }
      });
      zone.addEventListener('mouseleave', () => {
        tooltip.style.opacity = '0';
        const hoverLine = container.querySelector('.history-hover-line');
        if (hoverLine) hoverLine.style.opacity = '0';
      });
    });
    } catch (err) {
      console.error('[EmsCard] Error rendering history chart:', err);
      const container = this.shadowRoot.getElementById('history-chart-svg-container');
      if (container) {
        container.innerHTML = `<div style="text-align:center; padding:20px; color:#ef5350; font-size:0.9rem; opacity:0.8;">Error drawing history chart: ${err.message}</div>`;
      }
    }
  }

  _drawSolarChart() {
    try {
      if (!this._hass) return;

    const solarEntityId = 'sensor.pv_forecast_today';
    const solarState = this._hass.states[solarEntityId];

    let actual = Array(24).fill(0);
    let forecast = Array(24).fill(0);
    let forecastTomorrow = Array(24).fill(0);

    if (solarState && solarState.attributes) {
      const attrs = solarState.attributes;

      const toArray = (val) => {
        if (!val) return null;
        if (Array.isArray(val)) return val;
        if (typeof val === 'object') return Object.values(val);
        return null;
      };

      const actualRaw = toArray(attrs.actual_today_hourly);
      if (actualRaw) {
        actual = actualRaw.map(v => parseFloat(v) || 0);
      }

      const forecastRaw = toArray(attrs.hourly_forecast);
      if (forecastRaw) {
        forecast = forecastRaw.map(v => parseFloat(v) || 0);
      }
    }

    // Tomorrow forecast from sensor.pv_forecast_tomorrow
    const tomorrowState = this._hass.states['sensor.pv_forecast_tomorrow'];
    if (tomorrowState && tomorrowState.attributes) {
      const toArray = (val) => {
        if (!val) return null;
        if (Array.isArray(val)) return val;
        if (typeof val === 'object') return Object.values(val);
        return null;
      };
      const tomorrowRaw = toArray(tomorrowState.attributes.hourly_forecast);
      if (tomorrowRaw) {
        forecastTomorrow = tomorrowRaw.map(v => parseFloat(v) || 0);
      }
    }

    // Normalize arrays to exactly 24 entries
    while (actual.length < 24) actual.push(0);
    actual = actual.slice(0, 24);
    while (forecast.length < 24) forecast.push(0);
    forecast = forecast.slice(0, 24);
    while (forecastTomorrow.length < 24) forecastTomorrow.push(0);
    forecastTomorrow = forecastTomorrow.slice(0, 24);

    const container = this.shadowRoot.getElementById('solar-chart-svg-container');
    if (!container) return;

    // Cache key guard
    const solarKey = [actual.join(','), forecast.join(','), forecastTomorrow.join(',')].join('|');
    if (container._lastSolarKey === solarKey) return;
    container._lastSolarKey = solarKey;

    const maxVal = Math.max(1.0, ...actual, ...forecast, ...forecastTomorrow);

    // Chart dimensions
    const W = 540, H = 260;
    const padL = 42, padR = 12, padT = 18, padB = 38;
    const chartW = W - padL - padR;
    const chartH = H - padT - padB;
    const barW = Math.floor(chartW / 24) - 2;
    const barSpacing = Math.floor(chartW / 24);

    // Grid lines + Y labels
    let gridHtml = '';
    const gridCount = 4;
    for (let i = 0; i <= gridCount; i++) {
      const frac = i / gridCount;
      const val = maxVal * frac;
      const y = padT + chartH - chartH * frac;
      gridHtml += `<line x1="${padL}" y1="${y.toFixed(1)}" x2="${W - padR}" y2="${y.toFixed(1)}" stroke="rgba(255,255,255,0.05)" stroke-width="1"/>`;
      gridHtml += `<text x="${padL - 4}" y="${(y + 3).toFixed(1)}" fill="rgba(255,255,255,0.35)" font-size="8" text-anchor="end" font-weight="700">${val.toFixed(1)}</text>`;
    }

    // X axis labels (every 3 hours)
    let xLabelsHtml = '';
    for (let i = 0; i < 24; i += 3) {
      const x = padL + i * barSpacing + barSpacing / 2;
      xLabelsHtml += `<text x="${x.toFixed(1)}" y="${H - padB + 13}" fill="rgba(255,255,255,0.4)" font-size="8" text-anchor="middle" font-weight="700">${String(i).padStart(2,'0')}:00</text>`;
    }

    // Bars (actual today)
    let barsHtml = '<defs><linearGradient id="solar-bar-grad" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="#ff9800" stop-opacity="0.85"/><stop offset="100%" stop-color="#ff9800" stop-opacity="0.08"/></linearGradient></defs>';
    for (let i = 0; i < 24; i++) {
      const val = actual[i];
      const bh = (val / maxVal) * chartH;
      const x = padL + i * barSpacing + (barSpacing - barW) / 2;
      const y = padT + chartH - bh;
      if (bh > 0.5) {
        barsHtml += `<rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${barW}" height="${bh.toFixed(1)}" fill="url(#solar-bar-grad)" rx="3" ry="3"/>`;
      }
    }

    // Corrected Forecast Line (today)
    let points = [];
    for (let i = 0; i < 24; i++) {
      const x = padL + i * barSpacing + barSpacing / 2;
      const y = padT + chartH - (forecast[i] / maxVal) * chartH;
      points.push(`${x.toFixed(1)},${y.toFixed(1)}`);
    }
    const linePath = `M ${points.join(' L ')}`;

    // Dot markers on today forecast line
    let dotsHtml = '';
    for (let i = 0; i < 24; i++) {
      const x = padL + i * barSpacing + barSpacing / 2;
      const y = padT + chartH - (forecast[i] / maxVal) * chartH;
      dotsHtml += `<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="2.5" fill="#ffd54f" stroke="rgba(0,0,0,0.5)" stroke-width="1"/>`;
    }

    // Tomorrow Forecast Line (dashed cyan)
    let pointsTmr = [];
    for (let i = 0; i < 24; i++) {
      const x = padL + i * barSpacing + barSpacing / 2;
      const y = padT + chartH - (forecastTomorrow[i] / maxVal) * chartH;
      pointsTmr.push(`${x.toFixed(1)},${y.toFixed(1)}`);
    }
    const linePathTmr = `M ${pointsTmr.join(' L ')}`;

    // Dot markers on tomorrow forecast line
    let dotsTmrHtml = '';
    for (let i = 0; i < 24; i++) {
      if (forecastTomorrow[i] > 0) {
        const x = padL + i * barSpacing + barSpacing / 2;
        const y = padT + chartH - (forecastTomorrow[i] / maxVal) * chartH;
        dotsTmrHtml += `<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="2" fill="#4dd0e1" stroke="rgba(0,0,0,0.5)" stroke-width="1"/>`;
      }
    }

    // Invisible hover zones
    let hoverHtml = '';
    for (let i = 0; i < 24; i++) {
      const x = padL + i * barSpacing;
      const actVal = actual[i].toFixed(2);
      const foreVal = forecast[i].toFixed(2);
      const tmrVal = forecastTomorrow[i].toFixed(2);
      const hourStr = String(i).padStart(2, '0') + ':00';
      const centerX = padL + i * barSpacing + barSpacing / 2;
      hoverHtml += `<rect class="hov-solar" x="${x.toFixed(1)}" y="${padT}" width="${barSpacing}" height="${chartH}" fill="transparent" data-hour="${hourStr}" data-act="${actVal}" data-fore="${foreVal}" data-tmr="${tmrVal}" data-x="${centerX.toFixed(1)}" style="cursor:crosshair"/>`;
    }

    container.innerHTML = `
      <svg viewBox="0 0 ${W} ${H}" style="width:100%;height:auto;display:block;overflow:visible;">
        ${gridHtml}
        <line x1="${padL}" y1="${padT + chartH}" x2="${W - padR}" y2="${padT + chartH}" stroke="rgba(255,255,255,0.15)" stroke-width="1"/>
        ${xLabelsHtml}
        <!-- Hover Line -->
        <line class="hover-line" x1="0" y1="${padT}" x2="0" y2="${padT + chartH}" stroke="rgba(255, 255, 255, 0.3)" stroke-width="1.5" stroke-dasharray="3 3" style="opacity: 0; pointer-events: none; transition: opacity 0.1s;"/>
        ${barsHtml}
        <filter id="solar-line-glow"><feGaussianBlur stdDeviation="2.5" result="b"/><feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge></filter>
        <path d="${linePath}" fill="none" stroke="#ffd54f" stroke-width="2.5" stroke-linejoin="round" stroke-linecap="round" filter="url(#solar-line-glow)"/>
        ${dotsHtml}
        <!-- Tomorrow Forecast Line -->
        <filter id="tmr-line-glow"><feGaussianBlur stdDeviation="2" result="b"/><feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge></filter>
        <path d="${linePathTmr}" fill="none" stroke="#4dd0e1" stroke-width="2" stroke-linejoin="round" stroke-linecap="round" stroke-dasharray="5 3" filter="url(#tmr-line-glow)" opacity="0.85"/>
        ${dotsTmrHtml}
        ${hoverHtml}
      </svg>
    `;

    // Tooltip logic
    const tooltip = this.shadowRoot.getElementById('solar-chart-tooltip');
    if (!tooltip) return;

    container.querySelectorAll('.hov-solar').forEach(zone => {
      zone.addEventListener('mousemove', (e) => {
        const hour = zone.getAttribute('data-hour');
        const act = zone.getAttribute('data-act');
        const fore = zone.getAttribute('data-fore');
        const tmr = zone.getAttribute('data-tmr');
        tooltip.innerHTML = `
          <div class="tooltip-hour" style="color:#ff9800">${hour}</div>
          <div class="tooltip-row">
            <span class="tooltip-label">Actual:</span>
            <span class="tooltip-val" style="color:#ff9800">${act} kWh</span>
          </div>
          <div class="tooltip-row">
            <span class="tooltip-label">Today fcst:</span>
            <span class="tooltip-val" style="color:#ffd54f">${fore} kWh</span>
          </div>
          <div class="tooltip-row">
            <span class="tooltip-label">Tomorrow:</span>
            <span class="tooltip-val" style="color:#4dd0e1">${tmr} kWh</span>
          </div>
        `;
        const chartContainer = zone.closest('.chart-container');
        if (chartContainer) {
          const rect = chartContainer.getBoundingClientRect();
          let left = e.clientX - rect.left + 16;
          let top = e.clientY - rect.top - 80;
          if (left + 160 > rect.width) left = e.clientX - rect.left - 170;
          if (top < 0) top = e.clientY - rect.top + 16;
          tooltip.style.left = `${left}px`;
          tooltip.style.top = `${top}px`;
        }
        tooltip.style.opacity = '1';

        const xPos = zone.getAttribute('data-x');
        const hoverLine = container.querySelector('.hover-line');
        if (hoverLine && hoverLine.getAttribute('x1') !== xPos) {
          hoverLine.setAttribute('x1', xPos);
          hoverLine.setAttribute('x2', xPos);
          hoverLine.style.opacity = '1';
        }
      });
      zone.addEventListener('mouseleave', () => { 
        tooltip.style.opacity = '0'; 
        const hoverLine = container.querySelector('.hover-line');
        if (hoverLine) {
          hoverLine.style.opacity = '0';
        }
      });
    });
    } catch (err) {
      console.error('[EmsCard] Error drawing solar chart:', err);
      const container = this.shadowRoot.getElementById('solar-chart-svg-container');
      if (container) {
        container.innerHTML = `<div style="text-align:center; padding:20px; color:#ef5350; font-size:0.9rem; opacity:0.8;">Error drawing solar chart: ${err.message}</div>`;
      }
    }
  }

  _drawPriceChart() {
    try {
      if (!this._hass) return;

    const entityId = this._resolveConfigValue('entity', 'sensor.scheduler');
    if (!entityId) return;
    const stateObj = this._hass.states[entityId];
    if (!stateObj || !stateObj.attributes) return;

    const plan = stateObj.attributes.current_plan || [];
    if (plan.length === 0) {
      const container = this.shadowRoot.getElementById('price-chart-svg-container');
      if (container) container.innerHTML = '<div style="text-align:center; padding:20px; opacity:0.5;">No price schedule data available</div>';
      return;
    }

    // Filter to start from current local hour
    const now = new Date();
    const currentHour = now.getHours();
    const year = now.getFullYear();
    const month = String(now.getMonth() + 1).padStart(2, '0');
    const day = String(now.getDate()).padStart(2, '0');
    const todayStr = `${year}-${month}-${day}`;

    let displayPlan = plan.filter(slot => {
      return slot.date > todayStr || (slot.date === todayStr && slot.hour >= currentHour);
    });
    if (displayPlan.length === 0) {
      displayPlan = plan; // fallback
    }

    const container = this.shadowRoot.getElementById('price-chart-svg-container');
    if (!container) return;

    // Cache key guard
    const buyPrices = displayPlan.map(s => parseFloat(s.buy_price) || 0);
    const sellPrices = displayPlan.map(s => parseFloat(s.sell_price) || 0);
    const priceKey = buyPrices.join(',') + '|' + sellPrices.join(',');
    if (container._lastPriceKey === priceKey) return;
    container._lastPriceKey = priceKey;

    const N = displayPlan.length;
    const allPrices = [...buyPrices, ...sellPrices];
    let maxVal = Math.max(0.1, ...allPrices);
    let minVal = Math.min(0.0, ...allPrices);
    if (maxVal === minVal) {
      maxVal += 0.5;
      minVal -= 0.5;
    }

    // Chart dimensions
    const W = 540, H = 260;
    const padL = 42, padR = 12, padT = 18, padB = 38;
    const chartW = W - padL - padR;
    const chartH = H - padT - padB;
    const stepX = N > 1 ? chartW / (N - 1) : chartW;

    // Grid lines + Y labels
    let gridHtml = '';
    const gridCount = 4;
    for (let i = 0; i <= gridCount; i++) {
      const frac = i / gridCount;
      const val = minVal + (maxVal - minVal) * frac;
      const y = padT + chartH - chartH * frac;
      gridHtml += `<line x1="${padL}" y1="${y.toFixed(1)}" x2="${W - padR}" y2="${y.toFixed(1)}" stroke="rgba(255,255,255,0.05)" stroke-width="1"/>`;
      gridHtml += `<text x="${padL - 4}" y="${(y + 3).toFixed(1)}" fill="rgba(255,255,255,0.35)" font-size="8" text-anchor="end" font-weight="700">${val.toFixed(2)}</text>`;
    }

    // X axis labels (draw label every 4 hours to avoid overlap)
    let xLabelsHtml = '';
    for (let i = 0; i < N; i++) {
      if (i % 4 === 0 || i === N - 1) {
        const slot = displayPlan[i];
        const x = padL + i * stepX;
        xLabelsHtml += `<text x="${x.toFixed(1)}" y="${H - padB + 13}" fill="rgba(255,255,255,0.4)" font-size="8" text-anchor="middle" font-weight="700">${String(slot.hour).padStart(2,'0')}:00</text>`;
      }
    }

    // Line Paths
    let buyPoints = [];
    let sellPoints = [];
    for (let i = 0; i < N; i++) {
      const x = padL + i * stepX;
      const buyY = padT + chartH - ((buyPrices[i] - minVal) / (maxVal - minVal)) * chartH;
      const sellY = padT + chartH - ((sellPrices[i] - minVal) / (maxVal - minVal)) * chartH;
      if (isFinite(buyY)) buyPoints.push(`${x.toFixed(1)},${buyY.toFixed(1)}`);
      if (isFinite(sellY)) sellPoints.push(`${x.toFixed(1)},${sellY.toFixed(1)}`);
    }

    const buyPath = `M ${buyPoints.join(' L ')}`;
    const sellPath = `M ${sellPoints.join(' L ')}`;

    // Dot markers
    let dotsHtml = '';
    for (let i = 0; i < N; i++) {
      const x = padL + i * stepX;
      const buyY = padT + chartH - ((buyPrices[i] - minVal) / (maxVal - minVal)) * chartH;
      const sellY = padT + chartH - ((sellPrices[i] - minVal) / (maxVal - minVal)) * chartH;
      if (isFinite(buyY)) {
        dotsHtml += `<circle cx="${x.toFixed(1)}" cy="${buyY.toFixed(1)}" r="2.5" fill="#ff5252" stroke="rgba(0,0,0,0.5)" stroke-width="1"/>`;
      }
      if (isFinite(sellY)) {
        dotsHtml += `<circle cx="${x.toFixed(1)}" cy="${sellY.toFixed(1)}" r="2.5" fill="#4caf50" stroke="rgba(0,0,0,0.5)" stroke-width="1"/>`;
      }
    }

    // Hover Zones
    let hoverHtml = '';
    const hovW = N > 1 ? chartW / N : chartW;
    for (let i = 0; i < N; i++) {
      const slot = displayPlan[i];
      const x = padL + i * stepX - hovW / 2;
      const buyVal = buyPrices[i].toFixed(2);
      const sellVal = sellPrices[i].toFixed(2);
      const dayLabel = slot.date === todayStr ? 'Today' : (slot.date > todayStr ? 'Tomorrow' : slot.date);
      const timeStr = `${String(slot.hour).padStart(2, '0')}:00 (${dayLabel})`;
      const centerX = padL + i * stepX;
      hoverHtml += `<rect class="hov-price" x="${x.toFixed(1)}" y="${padT}" width="${hovW.toFixed(1)}" height="${chartH}" fill="transparent" data-time="${timeStr}" data-buy="${buyVal}" data-sell="${sellVal}" data-x="${centerX.toFixed(1)}" style="cursor:crosshair"/>`;
    }

    container.innerHTML = `
      <svg viewBox="0 0 ${W} ${H}" style="width:100%;height:auto;display:block;overflow:visible;">
        ${gridHtml}
        <line x1="${padL}" y1="${padT + chartH}" x2="${W - padR}" y2="${padT + chartH}" stroke="rgba(255,255,255,0.15)" stroke-width="1"/>
        ${xLabelsHtml}
        <!-- Hover Line -->
        <line class="hover-line" x1="0" y1="${padT}" x2="0" y2="${padT + chartH}" stroke="rgba(255, 255, 255, 0.3)" stroke-width="1.5" stroke-dasharray="3 3" style="opacity: 0; pointer-events: none; transition: opacity 0.1s;"/>
        <filter id="buy-line-glow"><feGaussianBlur stdDeviation="2" result="b"/><feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge></filter>
        <path d="${buyPath}" fill="none" stroke="#ff5252" stroke-width="2" stroke-linejoin="round" stroke-linecap="round" filter="url(#buy-line-glow)"/>
        <filter id="sell-line-glow"><feGaussianBlur stdDeviation="2" result="b"/><feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge></filter>
        <path d="${sellPath}" fill="none" stroke="#4caf50" stroke-width="2" stroke-linejoin="round" stroke-linecap="round" filter="url(#sell-line-glow)"/>
        ${dotsHtml}
        ${hoverHtml}
      </svg>
    `;

    // Tooltip logic
    const tooltip = this.shadowRoot.getElementById('price-chart-tooltip');
    if (!tooltip) return;

    container.querySelectorAll('.hov-price').forEach(zone => {
      zone.addEventListener('mousemove', (e) => {
        const time = zone.getAttribute('data-time');
        const buy = zone.getAttribute('data-buy');
        const sell = zone.getAttribute('data-sell');
        tooltip.innerHTML = `
          <div class="tooltip-hour" style="color:#ffffff">${time}</div>
          <div class="tooltip-row">
            <span class="tooltip-label">Buy:</span>
            <span class="tooltip-val" style="color:#ff5252">${buy} PLN/kWh</span>
          </div>
          <div class="tooltip-row">
            <span class="tooltip-label">Sell:</span>
            <span class="tooltip-val" style="color:#4caf50">${sell} PLN/kWh</span>
          </div>
        `;
        const chartContainer = zone.closest('.chart-container');
        if (chartContainer) {
          const rect = chartContainer.getBoundingClientRect();
          let left = e.clientX - rect.left + 16;
          let top = e.clientY - rect.top - 80;
          if (left + 160 > rect.width) left = e.clientX - rect.left - 170;
          if (top < 0) top = e.clientY - rect.top + 16;
          tooltip.style.left = `${left}px`;
          tooltip.style.top = `${top}px`;
        }
        tooltip.style.opacity = '1';

        const xPos = zone.getAttribute('data-x');
        const hoverLine = container.querySelector('.hover-line');
        if (hoverLine && hoverLine.getAttribute('x1') !== xPos) {
          hoverLine.setAttribute('x1', xPos);
          hoverLine.setAttribute('x2', xPos);
          hoverLine.style.opacity = '1';
        }
      });
      zone.addEventListener('mouseleave', () => { 
        tooltip.style.opacity = '0'; 
        const hoverLine = container.querySelector('.hover-line');
        if (hoverLine) {
          hoverLine.style.opacity = '0';
        }
      });
    });
    } catch (err) {
      console.error('[EmsCard] Error drawing price chart:', err);
      const container = this.shadowRoot.getElementById('price-chart-svg-container');
      if (container) {
        container.innerHTML = `<div style="text-align:center; padding:20px; color:#ef5350; font-size:0.9rem; opacity:0.8;">Error drawing price chart: ${err.message}</div>`;
      }
    }
  }

  _openModal(timestamp, currentMode) {
    const _entityId = this._resolveConfigValue('entity', 'sensor.scheduler');
    if (!_entityId || !this._hass.states[_entityId]) return;
    const attrs = this._hass.states[_entityId].attributes;
    const plan = attrs.current_plan || [];
    
    const parts = timestamp.split(' ');
    const dateStr = parts[0];
    const hourVal = parseInt(parts[1].split(':')[0], 10);
    const slot = plan.find(s => s.date === dateStr && s.hour === hourVal);
    if (!slot) return;

    this._editingTimestamp = timestamp;
    this.shadowRoot.getElementById('modal-title').innerText = timestamp;
    
    const overrides = attrs.overrides || {};
    const isManual = overrides[dateStr] &&
                     (overrides[dateStr][hourVal] !== undefined || overrides[dateStr][String(hourVal)] !== undefined);
    const rawOverride = isManual ?
                       (overrides[dateStr][hourVal] !== undefined ? overrides[dateStr][hourVal] : overrides[dateStr][String(hourVal)]) :
                       null;
    // Parse override: may be "action:target_soc"
    const overrideParts = rawOverride ? rawOverride.split(':', 2) : null;
    const activeOverrideAction = overrideParts ? overrideParts[0] : slot.action;
    const activeOverrideSoc = (overrideParts && overrideParts.length > 1) ? parseFloat(overrideParts[1]) : null;

    let modalMode = activeOverrideAction;
    if (modalMode === 'normal' || modalMode === 'pv_charge') {
      modalMode = 'sale_pv';
    } else if (modalMode === 'solar_export') {
      modalMode = 'sale_pv_no_bat';
    }
    this.shadowRoot.getElementById('modal-mode').value = modalMode;

    // Target SOC min limit set to 10.0%
    const minSocVal = 10.0;

    // Pre-set slider
    const slider = this.shadowRoot.getElementById('soc-slider');
    const sliderGroup = this.shadowRoot.getElementById('soc-slider-group');
    const sliderVal = this.shadowRoot.getElementById('soc-slider-val');
    if (slider) {
      slider.min = minSocVal;
      const rawDefaultSoc = activeOverrideSoc !== null ? activeOverrideSoc : (slot.soc !== undefined ? slot.soc : 80.0);
      const defaultSoc = Math.round(rawDefaultSoc * 2) / 2;
      slider.value = Math.max(minSocVal, Math.min(100, defaultSoc));
      if (sliderVal) sliderVal.innerText = parseFloat(slider.value).toFixed(1) + '%';
    }
    // Show/hide slider based on current mode
    if (sliderGroup) {
      if (activeOverrideAction === 'grid_charge' || activeOverrideAction === 'discharge') {
        sliderGroup.classList.add('visible');
      } else {
        sliderGroup.classList.remove('visible');
      }
    }

    const currency = attrs.unit_of_measurement || 'PLN';

    const buyEl = this.shadowRoot.getElementById('info-buy');
    const sellEl = this.shadowRoot.getElementById('info-sell');
    const currEl = this.shadowRoot.getElementById('info-currency');
    if (buyEl) {
      const buyPrice = slot.buy_price !== undefined ? parseFloat(slot.buy_price) : 0;
      buyEl.innerText = !isNaN(buyPrice) ? buyPrice.toFixed(4) : '0.0000';
    }
    if (sellEl) {
      const sellPrice = slot.sell_price !== undefined ? parseFloat(slot.sell_price) : 0;
      sellEl.innerText = !isNaN(sellPrice) ? sellPrice.toFixed(4) : '0.0000';
    }
    if (currEl) currEl.innerText = ` ${currency}`;

    const genEl = this.shadowRoot.getElementById('info-gen');
    const loadEl = this.shadowRoot.getElementById('info-load');
    const boilerEl = this.shadowRoot.getElementById('info-boiler');
    if (genEl) genEl.innerText = slot.pv_kwh !== undefined ? slot.pv_kwh.toFixed(2) : '0.00';
    if (loadEl) loadEl.innerText = slot.consumption_kwh !== undefined ? slot.consumption_kwh.toFixed(2) : '0.00';
    if (boilerEl) boilerEl.innerText = slot.planned_boiler_kwh !== undefined ? parseFloat(slot.planned_boiler_kwh).toFixed(2) : '0.00';

    // Show/hide power row based on mode
    const powerRow = this.shadowRoot.getElementById('info-power-row');
    if (powerRow) {
      if (activeOverrideAction === 'grid_charge' || activeOverrideAction === 'discharge') {
        powerRow.style.display = 'flex';
      } else {
        powerRow.style.display = 'none';
      }
    }

    const infoPower = this.shadowRoot.getElementById('info-power');
    if (infoPower) {
      infoPower.innerText = `${((slot.power_w || 0) / 1000).toFixed(2)} kW / ${slot.current_a || 0} A`;
    }
    
    const reasonEl = this.shadowRoot.getElementById('info-reason');
    if (reasonEl) {
      reasonEl.innerText = isManual ? 'Manual Override' : (slot.mapping_reason || 'Optimized by DP Engine');
    }

    const forecastEl = this.shadowRoot.getElementById('info-forecast-soc');
    if (forecastEl) {
      forecastEl.innerText = `${slot.soc !== undefined ? slot.soc.toFixed(1) : '--'}%`;
    }

    const tempRow = this.shadowRoot.getElementById('info-temp-row');
    if (tempRow) {
      const dpEntityId = attrs.profit_entity || 'sensor.dp';
      const dpState = this._hass && this._hass.states ? this._hass.states[dpEntityId] : null;
      const dpAttrs = (dpState && dpState.attributes) ? dpState.attributes : attrs;
      const histMap = dpAttrs.hist_hourly_temps || {};
      const nowD = new Date();
      const pad2 = (n) => String(n).padStart(2, '0');
      const todayIso = `${nowD.getFullYear()}-${pad2(nowD.getMonth() + 1)}-${pad2(nowD.getDate())}`;
      const isTodaySlot = (dateStr === todayIso);
      const fcstMap = isTodaySlot ? (dpAttrs.fcst_hourly_temps_today || {}) : (dpAttrs.fcst_hourly_temps_tomorrow || {});
      const factorsArr = isTodaySlot ? (dpAttrs.temp_factors_today || []) : (dpAttrs.temp_factors_tomorrow || []);

      const tHist = histMap[hourVal] !== undefined ? histMap[hourVal] : (histMap[String(hourVal)] !== undefined ? histMap[String(hourVal)] : dpAttrs.hist_avg_temp);
      const tFcst = fcstMap[hourVal] !== undefined ? fcstMap[hourVal] : (fcstMap[String(hourVal)] !== undefined ? fcstMap[String(hourVal)] : (isTodaySlot ? dpAttrs.outside_temp_now : dpAttrs.forecast_temp_tomorrow));
      const tFactor = (Array.isArray(factorsArr) && factorsArr[hourVal] !== undefined) ? parseFloat(factorsArr[hourVal]) : null;

      if (tHist !== undefined && tHist !== null || tFcst !== undefined && tFcst !== null || tFactor !== null) {
        tempRow.style.display = 'flex';
        const histEl = this.shadowRoot.getElementById('info-temp-hist');
        const fcstEl = this.shadowRoot.getElementById('info-temp-fcst');
        const facEl = this.shadowRoot.getElementById('info-temp-factor');
        if (histEl) histEl.innerText = (tHist !== undefined && tHist !== null) ? `${parseFloat(tHist).toFixed(1)}°C` : '--';
        if (fcstEl) fcstEl.innerText = (tFcst !== undefined && tFcst !== null) ? `${parseFloat(tFcst).toFixed(1)}°C` : '--';
        if (facEl) {
          if (tFactor !== null && !isNaN(tFactor)) {
            facEl.innerText = `${tFactor.toFixed(2)}x`;
            facEl.style.color = tFactor > 1.005 ? '#ff7043' : (tFactor < 0.995 ? '#66bb6a' : '#03a9f4');
          } else {
            facEl.innerText = '1.00x';
            facEl.style.color = '#03a9f4';
          }
        }
      } else {
        tempRow.style.display = 'none';
      }
    }

    this.shadowRoot.getElementById('modal').classList.add('open');
  }

  _closeModal() {
    this.shadowRoot.getElementById('modal').classList.remove('open');
  }

  async _clearOverride() {
    const parts = this._editingTimestamp.split(' ');
    const dateStr = parts[0];
    const hourVal = parseInt(parts[1].split(':')[0], 10);

    try {
      await this._hass.callService('ems', 'clear_manual_override', {
        date: dateStr,
        hour: hourVal
      });
      this._closeModal();
    } catch (e) {
      console.error('[EmsCard] Clear override failed', e);
      alert('Failed to clear override: ' + e.message);
    }
  }

  async _saveOverride() {
    const action = this.shadowRoot.getElementById('modal-mode').value;
    const parts = this._editingTimestamp.split(' ');
    const dateStr = parts[0];
    const hourVal = parseInt(parts[1].split(':')[0], 10);

    const serviceData = {
      date: dateStr,
      hour: hourVal,
      action: action
    };

    // Include target_soc for grid_charge / discharge
    if (action === 'grid_charge' || action === 'discharge') {
      const slider = this.shadowRoot.getElementById('soc-slider');
      if (slider) {
        serviceData.target_soc = parseFloat(slider.value);
      }
    }

    try {
      await this._hass.callService('ems', 'set_manual_override', serviceData);
      this._closeModal();
    } catch (e) {
      console.error('[EmsCard] Set override failed', e);
      alert('Failed to set override: ' + e.message);
    }
  }

  _onModeChange(value) {
    const sliderGroup = this.shadowRoot.getElementById('soc-slider-group');
    const powerRow = this.shadowRoot.getElementById('info-power-row');
    if (value === 'grid_charge' || value === 'discharge') {
      if (sliderGroup) sliderGroup.classList.add('visible');
      if (powerRow) powerRow.style.display = 'flex';
    } else {
      if (sliderGroup) sliderGroup.classList.remove('visible');
      if (powerRow) powerRow.style.display = 'none';
    }
  }

  _onSocSliderInput(value) {
    const sliderVal = this.shadowRoot.getElementById('soc-slider-val');
    if (sliderVal) sliderVal.innerText = parseFloat(value).toFixed(1) + '%';
  }

  _handleSocClick() {
    const socHero = this.shadowRoot ? this.shadowRoot.getElementById('soc-hero') : null;
    const dataEntity = socHero ? socHero.getAttribute('data-entity') : null;
    const entityId = this._resolveConfigValue('entity', 'sensor.scheduler');
    const stateObj = this._hass && this._hass.states ? this._hass.states[entityId] : null;
    const attrs = stateObj ? stateObj.attributes : {};

    let target = dataEntity || this._resolveConfigValue(
      'battery_soc_entity',
      this._resolveConfigValue(
        'battery_entity',
        this._resolveConfigValue(
          'soc_entity',
          attrs.battery_soc_entity || attrs.bat_soc_entity || null
        )
      )
    );

    if ((!target || !this._hass.states[target]) && this._hass && this._hass.states) {
      const found = Object.keys(this._hass.states).find(e =>
        e.startsWith('sensor.') && (e.includes('battery_soc') || e.includes('battery_level') || e.endsWith('_battery') || e === 'sensor.battery')
      );
      if (found) target = found;
    }

    this._handleMoreInfo(target || entityId || 'sensor.scheduler');
  }

  _handleProfitClick() {
    const profitHero = this.shadowRoot ? this.shadowRoot.getElementById('profit-hero') : null;
    const dataEntity = profitHero ? profitHero.getAttribute('data-entity') : null;
    const entityId = this._resolveConfigValue('entity', 'sensor.scheduler');
    const stateObj = this._hass && this._hass.states ? this._hass.states[entityId] : null;
    const attrs = stateObj ? stateObj.attributes : {};

    let target = dataEntity || this._resolveConfigValue(
      'profit_entity',
      attrs.profit_entity || (this._hass && this._hass.states && this._hass.states['sensor.today_profit'] ? 'sensor.today_profit' : (this._hass && this._hass.states && this._hass.states['sensor.dp'] ? 'sensor.dp' : null))
    );

    if ((!target || !this._hass.states[target]) && this._hass && this._hass.states) {
      if (this._hass.states['sensor.today_profit']) {
        target = 'sensor.today_profit';
      } else if (this._hass.states['sensor.dp']) {
        target = 'sensor.dp';
      }
    }

    this._handleMoreInfo(target || entityId || 'sensor.scheduler');
  }

  _handleMoreInfo(entityId) {
    const target = entityId || this._config.entity || 'sensor.scheduler';
    const event = new CustomEvent('hass-more-info', {
      detail: { entityId: target },
      bubbles: true,
      composed: true
    });
    this.dispatchEvent(event);
  }

  _getBatteryColor(soc) {
    if (soc < 20) return '#f44336';
    if (soc < 50) return '#ff9800';
    if (soc < 80) return '#ffeb3b';
    return '#4caf50';
  }

  getCardSize() { return 12; }
}

customElements.define('ems-scheduler-card', EmsSchedulerCard);
window.customCards = window.customCards || [];
window.customCards.push({ type: "ems-scheduler-card", name: "EMS Scheduler Card", preview: true });
