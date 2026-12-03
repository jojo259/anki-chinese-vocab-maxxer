from pathlib import Path
from functools import lru_cache
import csv
from collections import defaultdict
import math
import re

BASE_PATH = Path(__file__).resolve().parent
ASSETS_PATH = BASE_PATH / 'assets'
HSK_PATH = ASSETS_PATH / 'hsk'
CEDICT_PATH = ASSETS_PATH / 'cedict_ts.u8'
FREQ_PATH = ASSETS_PATH / 'word-freq.csv'

@lru_cache(maxsize=None)
def _build_hsk_map():
	hsk = {}
	for level in range(1, 7):
		fp = HSK_PATH / f'hsk{level}.csv'
		if not fp.exists():
			continue
		with fp.open(encoding='utf-8') as f:
			for line in f:
				word = line.split('|', 1)[0].strip()
				if word:
					hsk[word] = level
	return hsk

@lru_cache(maxsize=None)
def get_hsk_level(word: str):
	return _HSK_MAP.get(word)

@lru_cache(maxsize=None)
def cedict_to_diacritic(pinyin: str) -> str:
	vowel_tones = {
		'a': 'āáǎà', 'e': 'ēéěè', 'i': 'īíǐì',
		'o': 'ōóǒò', 'u': 'ūúǔù', 'ü': 'ǖǘǚǜ'
	}
	result = []
	for syl in pinyin.lower().split():
		tone = int(syl[-1]) if syl[-1].isdigit() else 5
		base = syl[:-1] if syl[-1].isdigit() else syl
		base = base.replace('u:', 'ü').replace('v', 'ü')
		target = None
		if tone != 5:
			for v in ('a','o','e'):
				if v in base:
					target = v
					break
			if target is None:
				if 'iu' in base:
					target = 'u'
				elif 'ui' in base:
					target = 'i'
				else:
					for ch in reversed(base):
						if ch in 'aeiouü':
							target = ch
							break
		if tone == 5 or target is None:
			result.append(base)
		else:
			acc = vowel_tones[target][tone-1]
			result.append(base.replace(target, acc, 1))
	return ''.join(result)

_NUMBERED_PINYIN_SYLLABLE = r'(?:[uU]:|[A-Za-züÜ])(?:u:|[a-zü])*[1-5]'
_NUMBERED_PINYIN_REFERENCE = re.compile(
	rf"\[({_NUMBERED_PINYIN_SYLLABLE}(?:[ \t,·'’-]*{_NUMBERED_PINYIN_SYLLABLE})*)\]"
)
_REFERENCE_SYLLABLE = re.compile(rf'({_NUMBERED_PINYIN_SYLLABLE})(?:[ \t]+(?=[a-zü]))?')


def _format_pinyin_reference(reference: re.Match[str]) -> str:
	def format_syllable(match: re.Match[str]) -> str:
		numbered = match[1]
		marked = cedict_to_diacritic(numbered)
		return marked.capitalize() if numbered[0].isupper() else marked

	reading = reference[1]
	if 'xx5' in reading.lower():  # CC-CEDICT placeholder for an unspecified reading.
		return reference[0]
	return f'[{_REFERENCE_SYLLABLE.sub(format_syllable, reading)}]'


_LOANWORD_NOTE = re.compile(
	r'loanword\b'
	r'|(?:Manchu|Mongolian|Japanese|Ming era) loanword$'
	r'|(?:borrowed )?from (?:Cantonese|English|Hebrew|Japanese|Sanskrit|Taiwanese)\b',
	re.IGNORECASE,
)


def _move_loanword_notes(sense: str) -> str:
	context = sense.lower()
	if 'loanword' not in context and 'from ' not in context:
		return sense
	parts, notes = [], []
	start = end = depth = 0
	for paren in re.finditer(r'[()]', sense):
		if paren[0] == '(':
			if depth == 0:
				start = paren.start()
			depth += 1
		elif depth:
			depth -= 1
			if depth == 0 and _LOANWORD_NOTE.match(sense[start + 1:paren.start()]):
				parts.append(sense[end:start].rstrip())
				end = paren.end()
				notes.append(sense[start:end])
	if not notes:
		return sense
	parts.append(sense[end:])
	meaning = ''.join(parts).strip()
	if not meaning:
		return sense
	return f"{meaning} {' '.join(notes)}"


_DEFINITION_SHORTHAND = re.compile(r'\b(?:sb|sth)\b')
_SHORTHAND_EXPANSIONS = {'sb': 'someone', 'sth': 'something'}
_VARIANT_PREFIX = r'(?:[a-z-]+ )*variant of '
_VARIANT_REFERENCE = re.compile(
	rf'{_VARIANT_PREFIX}([^\s|\[\]]+(?:\|[^\s|\[\]]+)?)(\[[^\[\]]+\])', re.IGNORECASE
)
_REFERENCE_OR_NOTE = re.compile(
	rf'{_VARIANT_PREFIX}|(?:see(?: also)?|used in|same as|cf\.|also written|'
	r'(?:also |Taiwan )?pr\.|pronounced|abbr\. (?:for|to)) |(?:\([^()]*\)\s*)+$',
	re.IGNORECASE,
)


def _remove_redundant_variants(word, pinyin, entries):
	if not any('variant of ' in sense.lower() for entry in entries for sense in entry):
		return entries
	senses = [sense.strip() for entry in entries for sense in entry]
	if not any(sense and not _REFERENCE_OR_NOTE.match(sense) for sense in senses):
		return entries

	def redundant(sense):
		variant = _VARIANT_REFERENCE.fullmatch(sense.strip())
		if not variant or variant[1].split('|')[-1] != word:
			return False
		reference = _NUMBERED_PINYIN_REFERENCE.fullmatch(variant[2])
		if not reference:
			return False
		reading = _format_pinyin_reference(reference)[1:-1]
		return ''.join(reading.lower().split()) == pinyin

	return [[sense for sense in entry if not redundant(sense)] for entry in entries]


def _format_definition(senses):
	defs = '; '.join(map(_move_loanword_notes, senses))
	defs = _NUMBERED_PINYIN_REFERENCE.sub(_format_pinyin_reference, defs)
	return _DEFINITION_SHORTHAND.sub(lambda match: _SHORTHAND_EXPANSIONS[match[0]], defs)


@lru_cache(maxsize=None)
def _build_cedict_groups():
	groups = defaultdict(dict)
	with CEDICT_PATH.open(encoding='utf-8') as f:
		for ln in f:
			if ln.startswith('#'):
				continue
			ln = ln.strip()
			if not ln:
				continue
			parts = ln.split(' ', 2)
			if len(parts) < 3:
				continue
			trad, simp, rest = parts
			pin = cedict_to_diacritic(rest.split(']')[0][1:])
			senses = rest.split(']', 1)[1][2:-1].split('/')
			senses = [sense for sense in senses if not sense.lstrip().startswith('CL:')]
			groups[simp].setdefault(pin, []).append(senses)
	for word, readings in groups.items():
		for pin, entries in readings.items():
			kept = _remove_redundant_variants(word, pin, entries)
			readings[pin] = [_format_definition(senses) for senses in kept if senses]
	return groups

_CEDICT_GROUPS = _build_cedict_groups()

@lru_cache(maxsize=None)
def get_definitions(word: str):
	readings = _CEDICT_GROUPS.get(word)
	if readings:
		return ' / '.join(' • '.join(entries) for entries in readings.values())
	return None

@lru_cache(maxsize=None)
def get_pinyin(word: str):
	readings = _CEDICT_GROUPS.get(word)
	if readings:
		return ' / '.join(readings)
	return None

@lru_cache(maxsize=None)
def _build_freq_maps():
	rank_map = {}
	weight_map = {}
	with FREQ_PATH.open(encoding='utf-8') as f:
		reader = csv.DictReader(f, delimiter='|')
		for idx,row in enumerate(reader,start=1):
			wd = row['Word']
			try:
				w = float(row['W/million']) / 1_000_000
			except:
				w = 0.0
			rank_map[wd] = idx
			weight_map[wd] = w
	return rank_map, weight_map

@lru_cache(maxsize=None)
def get_frequency_rank(word: str):
	return _RANK_MAP.get(word)

@lru_cache(maxsize=None)
def get_frequency_weight(word: str):
	return _WEIGHT_MAP.get(word)

def get_total_frequency_mass():
	return sum(_WEIGHT_MAP.values())

@lru_cache(maxsize=None)
def get_frequency_level(word: str):
	rank = get_frequency_rank(word)
	if rank is None:
		return None
	try:
		val = math.ceil(math.log2(rank / 100 + 1))
		return val
	except:
		return None

@lru_cache(maxsize=None)
def get_word_data(word: str):
	hsk = get_hsk_level(word)
	defs = get_definitions(word)
	freq_rank, freq_weight = get_frequency_rank(word), get_frequency_weight(word)
	pinyin = get_pinyin(word)
	freq_level = get_frequency_level(word)
	return hsk, defs, pinyin, freq_rank, freq_weight, freq_level

@lru_cache(maxsize=None)
def get_hsk_counts():
	counts = defaultdict(int)
	for lvl in _HSK_MAP.values():
		counts[lvl] += 1
	return dict(counts)

def get_all_words():
	return list(_RANK_MAP.keys())

_HSK_MAP = _build_hsk_map()
_RANK_MAP, _WEIGHT_MAP = _build_freq_maps()
