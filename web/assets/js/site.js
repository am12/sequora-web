// Landing page: configured links, sign-in card, figure lightbox, citation copy.
import { getConfig, getMe, money } from './api.js?v=20261209-email3';
import { $, $$ } from './dom.js';
import { mountSignIn } from './signin.js?v=20261209-email3';

const FIGURES = {
  fig1: ['assets/img/fig1-overview.webp?v=c587646', 'Figure 1 | Sequora overview. MCP server design, the calibrated claim–evidence framework, actor–critic refinement, and case studies in C. auris annotation, biosecurity screening of AI-redesigned proteins, and coral heat-response gene prioritization.'],
  fig2: ['assets/img/fig2-benchmarks.webp?v=c587646', 'Figure 2 | Benchmarks. (A) GeneTuring accuracy by module for Sequora, frontier models with and without web search, and published baselines. (B) Gene Ontology Fmax on 118 CAFA6 proteins, against function predictors, language models with and without tools, homology transfer and GO frequency.'],
  fig3: ['assets/img/fig3-c-auris.webp?v=c587646', 'Figure 3 | Expert evaluation of annotations for 111 previously unannotated C. auris proteins, including the Gwt1-family assignment and the curator scores for Sequora and the tool-free baseline.'],
  fig4: ['assets/img/fig4-biosecurity.webp?v=c587646', 'Figure 4 | Biosecurity screening of 3,439 AI-redesigned proteins of concern. Flags and high-risk-region misses for Sequora and four screening tools; the shaded region marks TM-score > 0.5 and ΔpLDDT > −10, where Sequora misses none of 1,720 variants.'],
  fig5: ['assets/img/fig5-acropora.webp?v=c587646', 'Figure 5 | Heat-response prioritization in A. hyacinthus. AUROC for recovering 179 heat-responsive genes among 7,259, for Sequora (with its critic), Sequora without its critic, the base model with tools, the base model alone and pre-stress expression.'],
};

async function main() {
  const cfg = await getConfig();

  for (const el of $$('[data-link]')) {
    const url = cfg.links[el.dataset.link];
    if (!url) continue;
    el.href = url;
    el.hidden = false;
    if (/^https?:/.test(url)) { el.target = '_blank'; el.rel = 'noopener'; }
  }
  separateLinks($('[data-resource-links]'));
  const allowance = Number(cfg.per_user_usd);
  for (const el of $$('[data-allowance]')) el.textContent = Number.isInteger(allowance) ? `$${allowance}` : money(allowance);

  if (cfg.demo_open === false) {
    showDemoClosed(cfg);
  } else {
    const me = await getMe().catch(() => null);
    if (me) showSignedIn(me);
    else mountSignIn($('[data-signin]'), { onSignedIn: () => { window.location.href = 'app'; } });
  }

  const dialog = $('[data-lightbox]');
  for (const button of $$('[data-zoom]')) {
    button.addEventListener('click', () => {
      const [src, caption] = FIGURES[button.dataset.zoom];
      $('[data-lightbox-img]').src = src;
      $('[data-lightbox-img]').alt = caption;
      $('[data-lightbox-caption]').textContent = caption;
      dialog.showModal();
    });
  }
  dialog.addEventListener('click', (ev) => { if (ev.target === dialog) dialog.close(); });

  const copy = $('[data-copy-citation]');
  copy.addEventListener('click', async () => {
    try {
      await navigator.clipboard.writeText($('[data-citation]').textContent.replace(/\s+/g, ' ').trim());
      copy.textContent = 'Copied';
    } catch {
      copy.textContent = 'Select the text to copy';
    }
    setTimeout(() => { copy.textContent = 'Copy citation'; }, 2000);
  });
}

function showSignedIn(me) {
  $('[data-signin]').hidden = true;
  $('[data-signed-in]').hidden = false;
  $('[data-email]').textContent = me.email;
  $('[data-remaining]').textContent = money(me.balance.remaining_usd);
  $('[data-demo-title]').textContent = 'Welcome back';
  for (const a of $$('[data-workspace-link]')) a.href = 'app';
}

// Static hosting before the demo server is live: the card says so instead of signing in.
function showDemoClosed(cfg) {
  $('[data-demo-title]').textContent = 'Opening soon';
  const contact = cfg.links.contact;
  const note = document.createElement('div');
  note.className = 'demo-closed';
  const p = document.createElement('p');
  p.textContent = 'The interactive demo opens here shortly. Once it does, each verified email receives an analysis balance for running Sequora on your own sequences.';
  note.append(p);
  if (contact) {
    const a = Object.assign(document.createElement('a'), { className: 'btn btn-secondary', href: contact, textContent: 'Contact the team' });
    note.append(a);
  }
  $('[data-signin]').replaceChildren(note);
}

// Accent bars between the visible links, as in the preprint's link line.
function separateLinks(container) {
  if (!container) return;
  const visible = [...container.children].filter((el) => el.tagName === 'A' && !el.hidden);
  visible.slice(1).forEach((a) => a.before(Object.assign(document.createElement('span'), { className: 'sep' })));
}

main();
