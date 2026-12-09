// Formatting for Sequora output: citation chips, evidence links, labels.
import { h } from './dom.js';

const ID_LIKE = /^[A-Za-z0-9][A-Za-z0-9_.:\/-]*$/;
const CITATION = /\[([A-Za-z][A-Za-z0-9 ._\/+&-]{0,40}?)\s*:\s*([^\]\n]{1,120})\]/g;

// "[UniProt:P00698]" and "[PMID: 1, 2]" become linked chips; everything else stays text.
export function richText(text) {
  const frag = document.createDocumentFragment();
  let last = 0;
  for (const m of String(text || '').matchAll(CITATION)) {
    frag.append(m.index > last ? text.slice(last, m.index) : '');
    const source = m[1].trim();
    const [first, ...rest] = m[2].split(/\s*[,;]\s*/).filter(Boolean);
    frag.append(citeChip(source, first));
    for (const piece of rest) {
      // "[UniProt:P00701, UniProt:P00703]" names its own source; "[Pfam:PF00062,
      // E-value 8.7e-49]" adds a remark, which stays text.
      const own = piece.match(/^([A-Za-z][A-Za-z0-9 ._\/+&-]{0,40}?)\s*:\s*(\S.*)$/);
      if (own && ID_LIKE.test(own[2])) frag.append(citeChip(own[1], own[2]));
      else frag.append(ID_LIKE.test(piece) ? citeChip(source, piece) : ` (${piece})`);
    }
    last = m.index + m[0].length;
  }
  frag.append(text ? text.slice(last) : '');
  return frag;
}

export function citeChip(source, id) {
  const label = `${source} ${id}`.trim();
  const url = linkFor(source, id);
  return url
    ? h('a', { class: 'cite', href: url, target: '_blank', rel: 'noopener noreferrer', title: `Open ${label}` }, label)
    : h('span', { class: 'cite' }, label);
}

export function linkFor(source, rawId, given) {
  if (given && /^https?:\/\//.test(given)) return given;
  const s = String(source || '').toLowerCase().replace(/[^a-z0-9]/g, '');
  const id = String(rawId || '').trim().replace(/^(sp|tr)\|/, '').split(/[|\s]/)[0];
  if (!id) return null;
  const e = encodeURIComponent;
  if (/^go:\d{7}$/i.test(id) || s === 'go' || s.includes('geneontology')) {
    const go = /^\d{7}$/.test(id) ? `GO:${id}` : id.toUpperCase();
    return /^GO:\d{7}$/.test(go) ? `https://amigo.geneontology.org/amigo/term/${go}` : null;
  }
  if (/^rs\d+$/i.test(id) || s.includes('dbsnp')) return `https://www.ncbi.nlm.nih.gov/snp/${e(id)}`;
  if (s.includes('pmc') || /^PMC\d+$/i.test(id)) return `https://pmc.ncbi.nlm.nih.gov/articles/${e(id)}/`;
  if (s.includes('pubmed') || s === 'pmid' || s.includes('literature')) {
    const pmid = id.replace(/\D/g, '');
    return pmid ? `https://pubmed.ncbi.nlm.nih.gov/${pmid}/` : null;
  }
  if (s.includes('doi') || /^10\.\d{4,}\//.test(id)) return `https://doi.org/${id}`;
  if (s.includes('uniref')) return `https://www.uniprot.org/uniref/${e(id)}`;
  if (s.includes('uniprot') || s.includes('swissprot') || s.includes('trembl') || s.includes('mmseqs') || s.includes('blast')) {
    return /^[A-Z][0-9][A-Z0-9]{3}[0-9](-\d+)?$|^[A-Z0-9]{10}$/i.test(id) ? `https://www.uniprot.org/uniprotkb/${e(id)}` : null;
  }
  if (s.includes('pfam') || /^PF\d{5}$/i.test(id)) return `https://www.ebi.ac.uk/interpro/entry/pfam/${e(id)}/`;
  if (s.includes('interpro') || /^IPR\d{6}$/i.test(id)) return `https://www.ebi.ac.uk/interpro/entry/InterPro/${e(id)}/`;
  if (s.includes('alphafold')) return `https://alphafold.ebi.ac.uk/entry/${e(id)}`;
  if (s.includes('pdb')) return `https://www.rcsb.org/structure/${e(id)}`;
  if (s.includes('kegg')) return `https://www.kegg.jp/entry/${e(id)}`;
  if (s.includes('reactome')) return `https://reactome.org/content/detail/${e(id)}`;
  if (s.includes('ensembl') || /^ENS[A-Z]*[GTP]\d{11}/.test(id)) return `https://www.ensembl.org/id/${e(id)}`;
  if (s.includes('clinvar')) return /^\d+$/.test(id) ? `https://www.ncbi.nlm.nih.gov/clinvar/variation/${id}/` : `https://www.ncbi.nlm.nih.gov/clinvar/?term=${e(id)}`;
  if (s.includes('omim')) return /^\d+$/.test(id) ? `https://omim.org/entry/${id}` : null;
  if (s.includes('string')) return `https://string-db.org/cgi/network?identifiers=${e(id)}`;
  if (s.includes('rnacentral')) return `https://rnacentral.org/rna/${e(id)}`;
  if (s.includes('gtex')) return `https://gtexportal.org/home/gene/${e(id)}`;
  if (s.includes('refseq') || s.includes('genbank') || s.includes('ncbi') || /^[NXY][MPRC]_\d+/.test(id)) {
    return `https://www.ncbi.nlm.nih.gov/search/all/?term=${e(id)}`;
  }
  return null;
}

export const titleCase = (s) => String(s || '').replace(/_/g, ' ').toLowerCase().replace(/^\w/, (c) => c.toUpperCase());

export const SERVERS = {
  'sequence-search': 'Sequence search',
  'genome-annotation': 'Genome annotation',
  'protein-analysis': 'Protein analysis',
  'variant-regulation': 'Variants & regulation',
  'pathways-disease': 'Pathways & disease',
  'literature-utilities': 'Literature',
  claude: 'Agent',
};

// Mirrors server/sequences.py closely enough for instant feedback.
export function inspectSequence(text, maxLength) {
  const lines = String(text || '').trim().split(/\r?\n/);
  if (!lines[0]) return { empty: true };
  let header = '';
  if (lines[0].startsWith('>')) header = lines.shift().slice(1).trim();
  if (lines.some((l) => l.startsWith('>'))) return { error: 'Paste one sequence at a time.' };
  const body = lines.join('').replace(/[\s\d]/g, '').toUpperCase().replace(/\*+$/, '');
  const bad = [...new Set(body.replace(/[A-Z]/g, ''))];
  if (bad.length) return { error: `Contains characters that are not residues: ${bad.slice(0, 5).join(' ')}` };
  if (body.length < 10) return { error: 'Needs at least 10 residues.' };
  if (body.length > maxLength) return { error: `Up to ${maxLength.toLocaleString()} residues; this has ${body.length.toLocaleString()}.` };
  const nuc = /^[ACGTUNRYKMSWBDHV]+$/.test(body) && (body.match(/[ACGTU]/g) || []).length >= 0.9 * body.length;
  const kind = nuc ? (body.includes('U') && !body.includes('T') ? 'rna' : 'dna') : 'protein';
  return { kind, length: body.length, header };
}

export const describeKind = (kind, length) =>
  `${{ dna: 'DNA', rna: 'RNA', protein: 'Protein' }[kind] || 'Sequence'} · ${Number(length).toLocaleString()} ${kind === 'protein' ? 'aa' : 'nt'}`;

export function relativeTime(epochSeconds) {
  const s = Math.max(0, Date.now() / 1000 - epochSeconds);
  if (s < 60) return 'just now';
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  return new Date(epochSeconds * 1000).toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
}

export function duration(seconds) {
  const s = Math.max(0, Math.round(seconds));
  return s < 60 ? `${s}s` : `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
}
