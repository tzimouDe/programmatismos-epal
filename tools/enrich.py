"""Enrich the static catalogue using public exam PDF links, without publishing PDF text.
Run from any directory. Requires requests, beautifulsoup4 and pymupdf.
The checked seed is never removed. Automatic tags are explicitly marked unreviewed.
"""
from pathlib import Path
import json, re, unicodedata, hashlib, sys, time
from urllib.parse import urljoin, unquote
from concurrent.futures import ThreadPoolExecutor
import requests
from bs4 import BeautifulSoup
import fitz
ROOT=Path(__file__).resolve().parents[1]
SEED=ROOT/'data.js'
HEADERS={'User-Agent':'Mozilla/5.0 (compatible; EPAL educational index; public document references)'}
def plain(s):
 return ''.join(c for c in unicodedata.normalize('NFD',s.lower()) if unicodedata.category(c)!='Mn').replace('ς','σ')
RULES={
 'lists':r'λιστ|\bappend\s*\(|\bpop\s*\(|\binsert\s*\(|\bremove\s*\(',
 'loops':r'επαναληψ|\bfor\b|\bwhile\b|\brange\s*\(',
 'strings':r'συμβολοσειρ|\bstring\b|\bstr\s*\(|χαρακτηρ(?:α|εσ|ων)|\bslice\b',
 'selection':r'δομ[ηε]\w*\s+επιλογ|\bif\b|\belif\b|\belse\b|\bαν\b|\bεαν\b',
 'logic':r'λογικ|\btrue\b|\bfalse\b|\band\b|\bor\b|\bnot\b',
 'tf':r'σωστ[οη]\w*\s*[,.;]?\s*(?:αν|η)|σωστο.{0,90}λαθοσ|λαθοσ.{0,90}σωστο',
 'blanks':r'\bκεν[αο]\b|συμπληρωσ\w*.{0,30}κεν',
 'oop':r'αντικειμενοστραφ|κλασ[ηε]|στιγμιοτυπ|\bclass\b|__init__|\bself\b|κληρονομ|πολυμορφ',
 'queue':r'\bουρα\w*|\bfifo\b|\benqueue\b|\bdequeue\b',
 'stack':r'στοιβα|\blifo\b|\bpush\s*\(',
 'sort':r'ταξινομ|φυσαλιδ|\bbubble\b|\bsort\b',
 'binary':r'δυαδικ\w*\s+αναζητ|\bbinary\b',
 'linear':r'σειριακ\w*\s+αναζητ|γραμμικ\w*\s+αναζητ|\bsequential\b',
 'functions':r'συναρτησ|υποπρογραμμα|\bdef\b|\breturn\b|παραμετρ',
 'files':r'αρχει[οωα]|\bopen\s*\(|\bclose\s*\(|\breadline\s*\(|\bwrite\s*\(|\.txt\b',
 'expressions':r'τελεστ|εκφρασ|\bpow\s*\(|\bdivmod\s*\(|\bint\s*\(|\bfloat\s*\(',
 'matching':r'αντιστοιχ|στηλη\s*[αa].{0,100}στηλη\s*[βb]',
 'trace':r'τιμεσ που εμφανιζ|αποτελεσμα που θα εμφανι|πινακα\s+τιμ|κατα την εκτελεση|τι εκτυπων',
 'validation':r'ελεγχο\w*\s+(?:εγκυροτ|ορθοτ)|εγκυρ\w*\s+τιμ',
 'metrics':r'μεσο\w*\s+ορο|αθροισ|ποσοστ|πληθοσ|συνολικ',
 'extrema':r'μεγιστ|ελαχιστ|μεγαλυτερ|μικροτερ',
 'algorithms':r'αλγοριθμ|διαγραμμα\s+ροη|ψευδοκωδικ',
 'variables':r'μεταβλητ|τυπ\w*\s+δεδομεν|εμβελεια|\braw_input\b',
}
CONVERT=r'μετατρ[εο]|αντικαταστ|ξαναγραψ|ισοδυναμ|αντι τησ εντολησ|αντι για'
def tags(s,ref):
 n=plain(s); result=[k for k,p in RULES.items() if re.search(p,n,re.S)]
 if re.search(CONVERT,n) and re.search(r'\bif\b|\belif\b|επιλογ',n): result.append('ifconvert')
 if re.search(CONVERT,n) and re.search(r'\bfor\b|\bwhile\b|επαναληψ',n):result.append('loopconvert')
 if ref.startswith(('Γ','Δ')):result.append('program')
 return result or ['other']
def fetch(url):
 return requests.get(url,headers=HEADERS,timeout=(8,20))
def candidates(ex):
 result=[ex['pdf']] if ex.get('pdf') else []
 try:
  r=fetch(ex['source']);r.raise_for_status();soup=BeautifulSoup(r.text,'html.parser')
  for a in soup.select('a[href]'):
   href=urljoin(r.url,a['href']); label=plain(a.get_text(' ',strip=True)); name=plain(unquote(href))
   if '.pdf' in name and ('programmatism' in name or 'programatism' in name or 'προγραμματισμ' in label):
    if 'δικτυ' not in label and 'λυσεισ' not in label and 'απαντησ' not in label:result.append(href)
 except Exception as e: print('SOURCE',ex['id'],str(e),file=sys.stderr)
 return list(dict.fromkeys(result))
# Accept Latin and Greek exam labels, but not prose numbered lists.
MARK=re.compile(r'^\s*([ΑAΒBΓΔ])\s*(\d{1,2})\s*[.．:]\s*(.*)$')
TOP=re.compile(r'^\s*ΘΕΜΑ\s+([ΑAΒBΓΔ])\s*$',re.I)
SUB=re.compile(r'^\s*([αβγδεστ])\s*[.)]\s*(.*)$')
def greek(c):return {'A':'Α','B':'Β'}.get(c,c)
def strip_noise(s):
 return bool(re.search(r'^\s*(?:ΑΡΧΗ\s+\d|ΤΕΛΟΣ\s+\d|Ανακτήθηκε από|https?://edu\.klimaka)',s,re.I))
def scan(doc):
 result=[]; active=None; topic=None
 for pno,p in enumerate(doc,1):
  lines=p.get_text('text',sort=True).splitlines()
  for line in lines:
   line=line.replace('\u00a0',' ').strip()
   if not line or strip_noise(line):continue
   if re.match(r'^\s*(?:Επισημάνσεις|ΟΔΗΓΙΕΣ\s+ΓΙΑ)',line,re.I):
    if active:result.append(active);active=None
    return result
   t=TOP.match(line)
   if t:
    if active:result.append(active);active=None
    topic=greek(t[1]);continue
   m=MARK.match(line)
   if m and (not topic or greek(m[1])==topic):
    if active:result.append(active)
    active={'ref':greek(m[1])+m[2],'page':pno,'text':m[3]};continue
   if active:active['text']+='\n'+line
 if active:result.append(active)
 return result

def parse(ex,url,labels):
 r=fetch(url);r.raise_for_status();raw=r.content
 if not raw.startswith(b'%PDF'):raise ValueError('not PDF')
 with fitz.open(stream=raw,filetype='pdf') as doc:
  header=plain(doc[0].get_text())
  if not re.search(r'προγραμματισμοσ\s+υπολογιστων',header) or str(ex['year']) not in header:raise ValueError('subject/year not verified')
  ep='e' if 'επαναληπτικ' in header else 'u' if 'υπολειπομεν' in header else 'o' if 'ομογεν' in header else 'r'
  if ep=='r' and 'εσπερινων' in header and 'ημερησιων' not in header:ep='n'
  if ex['period']=='e' and ep!='e':raise ValueError('wrong exam period')
  if ex['period']=='u' and ep!='u':raise ValueError('wrong exam period')
  audience='Ημερήσια / Εσπερινά' if 'εσπερινων' in header and 'ημερησιων' in header else 'Εσπερινά' if 'εσπερινων' in header else 'Ημερήσια' if 'ημερησιων' in header else 'ΕΠΑΛ'
  records=scan(doc)
  if not records:raise ValueError('no recognised question numbering')
 return ep,audience,records,hashlib.sha256(raw).hexdigest()

def work(ex,labels):
 found=[]; errors=[]
 for url in candidates(ex):
  try:
   ep,aud,records,sha=parse(ex,url,labels);found.append((url,ep,aud,records,sha))
  except Exception as e:errors.append(str(e));print('PDF',ex['id'],url,str(e),file=sys.stderr)
 return ex,found,errors

def main():
 bank=json.loads(SEED.read_text(encoding='utf-8').strip().removeprefix('window.BANK = ').removesuffix(';'))
 exs={x['id']:x for x in bank['archives']}; items={x['id']:x for x in bank['items']};seen={};report=[]
 # Preserve source order so the regular listing wins before a duplicate supplementary listing.
 with ThreadPoolExecutor(max_workers=4) as pool:results=list(pool.map(lambda ex:work(ex,bank['categories']),bank['archives']))
 for ex,found,errors in results:
  report.append({'exam':ex['id'],'pdfs_found':len(found),'errors':errors})
  for url,ep,aud,records,sha in found:
   if sha in seen:continue
   eid=f"{ex['year']}-{ep}";original=exs.get(eid)
   # Distinct PDFs in one period get their own identifier instead of overwriting.
   if eid in seen.values():
    suffix=2
    while f'{eid}-{suffix}' in exs:suffix+=1
    eid=f'{eid}-{suffix}';original=None
   seen[sha]=eid
   target=dict(original or ex,id=eid,period=ep,pdf=url,audience=aud,status='PDF · αυτόματη ανάκτηση')
   exs[eid]=target
   for rec in records:
    ref=rec['ref']; canon=lambda s:s.replace('A','Α').replace('B','Β')
    # Do not duplicate or replace manually checked cards (including checked subparts).
    if any(x['exam']==eid and (canon(x['ref'])==ref or (canon(x['ref']).startswith(ref) and canon(x['ref'])[len(ref):] in ('α','β','γ','δ','ε','στ'))) for x in items.values()):continue
    tg=tags(rec['text'],ref); title=' / '.join(bank['categories'][t] for t in tg[:3])
    qid=f'{eid}-{ref}';items[qid]=dict(id=qid,exam=eid,ref=ref,title=title,tags=tg,page=rec['page'],verified=False)
 bank['archives']=sorted(exs.values(),key=lambda x:(-x['year'],x['period'],x['id']))
 bank['items']=list(items.values()); SEED.write_text('window.BANK = '+json.dumps(bank,ensure_ascii=False,indent=2)+';\n',encoding='utf-8')
 (ROOT/'import-report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
 print(f"Catalogue: {len(bank['archives'])} periods / {len(bank['items'])} references; {len(seen)} PDFs parsed.")
 if not seen:print('WARNING: no PDFs were fetched; original catalogue preserved.',file=sys.stderr)
if __name__=='__main__':main()
