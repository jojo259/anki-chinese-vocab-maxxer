from aqt import mw, gui_hooks
from aqt.qt import QAction, QDialog, QVBoxLayout, QLabel, QPushButton
from aqt.utils import tooltip
from anki.consts import CARD_TYPE_NEW
from .data import (
	get_word_data,
	get_frequency_weight,
	get_total_frequency_mass,
	get_frequency_rank,
	get_frequency_level,
	get_hsk_counts,
	get_hsk_level,
	get_all_words,
)
from .duplicates import setup_duplicate_warning
import math
import random
import time
from heapq import nsmallest
from itertools import islice

_FREQUENCY_LEVEL_RANGES = tuple((100 * (2 ** (level - 1) - 1) + 1, 100 * (2 ** level - 1)) for level in range(1, 7))

def _simulate_new_words(known, count, spread):
	words = get_all_words()
	if spread == 0:
		return set(islice((word for word in words if word not in known), count))
	slope = math.log(2) / (50 * 100 ** (spread / 100))
	rng = random.Random(0)
	def candidates():
		for rank, word in enumerate(words, 1):
			# Assign every rank a stable key, even when its word is already known.
			u = (rng.getrandbits(32) + 0.5) / 4294967296
			if word not in known:
				yield math.log(-math.log(u)) + slope * rank, word
	return {word for _, word in nsmallest(count, candidates())}

_session_start_ms = int(time.time() * 1000)
_session_gain = 0.0
_pre_review_retrievabilities = {}

def on_update_all():
	cnt = 0
	col = mw.col
	for nid in col.find_notes("note:chinese-word"):
		note = col.get_note(nid)
		word = note['word']
		hsk, defs, pinyin, freq_rank, freq_weight, freq_level = get_word_data(word)
		freq_weight = freq_weight or 0.0000000001
		hsk_str = str(hsk or '')
		defs_str = defs or ''
		pin_str = pinyin or ''
		if not defs_str or not pin_str:
			continue
		freq_rank_str = str(freq_rank or '')
		freq_weight_str = f'1 / {readable_number(1 / freq_weight)}'
		freq_level_str = str(freq_level or '')
		if not (
			note['hsk'] == hsk_str and
			note['definition'] == defs_str and
			note['freq-rank'] == freq_rank_str and
			note['freq-weight'] == freq_weight_str and
			note['freq-level'] == freq_level_str and
			note['pinyin'] == pin_str
		):
			note['pinyin'] = pin_str
			note['freq-rank'] = freq_rank_str
			note['freq-weight'] = freq_weight_str
			note['freq-level'] = freq_level_str
			note['definition'] = defs_str
			note['hsk'] = hsk_str
			col.update_note(note)
			cnt += 1
			if cnt % 100 == 0:
				print(f'updated {cnt} chinese notes')
	tooltip(f"Updated {cnt} notes")

import datetime
from bisect import bisect_left
from aqt.qt import (
	QAction, QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QCheckBox, QSpinBox, QSlider,
	QWidget, QPainter, QColor, Qt, QBrush, QPen, QRectF, QTimer, QTableWidget, QTableWidgetItem, QHeaderView, QToolTip,
	QPainterPath, QPointF, QLinearGradient, QComboBox, QSizePolicy, QStackedWidget, QGridLayout, QButtonGroup, QEvent, QApplication, pyqtSignal
)

class FrequencyGraph(QWidget):
	plot_size_changed = pyqtSignal()

	def __init__(self, parent=None):
		super().__init__(parent)
		self.setMouseTracking(True)
		self.bucket_counts = []
		self.unreviewed_counts = []
		self.simulated_counts = []
		self.bucket_stats_list = []
		self.bucket_size = 100
		self.plot_size = None
		self.max_rank = 10000
		self.group_mode = "frequency"
		self.level_totals = {}
		self.color_by_recency = False
		self.bar_rects = [] # (rect, bucket_index)
		self.setMinimumHeight(260)

	def set_config(self, bucket_size, max_rank):
		self.bucket_size = bucket_size
		self.max_rank = max_rank

	def set_group_mode(self, mode, totals=None):
		self.group_mode = mode
		self.level_totals = totals or {}

	def set_data(self, bucket_counts, unreviewed_counts=None, simulated_counts=None, bucket_stats_list=None):
		self.bucket_counts = bucket_counts
		self.unreviewed_counts = unreviewed_counts if unreviewed_counts else []
		self.simulated_counts = simulated_counts if simulated_counts else []
		self.bucket_stats_list = bucket_stats_list if bucket_stats_list else []
		self.update()

	@staticmethod
	def _recency_color(age):
		if age is None:
			return QColor("#7b8798")
		age = min(365.0, max(0.0, age))
		if age <= 1:
			start, end = (255, 255, 255), (0, 191, 255)
			fraction = age
		elif age <= 7:
			start, end = (0, 191, 255), (0, 0, 255)
			fraction = (age - 1) / 6
		else:
			start, end = (0, 0, 255), (4, 17, 38)
			fraction = math.log1p((age - 7) / 7) / math.log1p((365 - 7) / 7)
		return QColor(*(round(a + (b - a) * fraction) for a, b in zip(start, end)))

	def mouseMoveEvent(self, event):
		self._show_tooltip(event.position(), event.globalPosition().toPoint())

	def enterEvent(self, event):
		super().enterEvent(event)
		self._show_tooltip(event.position(), event.globalPosition().toPoint())

	def leaveEvent(self, event):
		QToolTip.hideText()
		super().leaveEvent(event)

	def event(self, event):
		if event.type() == QEvent.Type.ToolTip:
			if not self._show_tooltip(event.pos(), event.globalPos()):
				event.ignore()
			return True
		return super().event(event)

	def _show_tooltip(self, position, global_position):
		px, py = position.x(), position.y()
		tooltip_text = ""
		
		# Each bucket is hoverable across the full plot height.
		for rect, idx in self.bar_rects:
			if rect.left() <= px < rect.right() and rect.top() <= py < rect.bottom():
				# Calculate stats for this bucket
				count = self.bucket_counts[idx] if idx < len(self.bucket_counts) else 0
				unrev_count = 0
				if idx < len(self.unreviewed_counts):
					unrev_count = self.unreviewed_counts[idx]
				stats = self.bucket_stats_list[idx] if idx < len(self.bucket_stats_list) else {}
				unrev_count = stats.get('count_unreviewed', unrev_count)
				
				if self.group_mode != "frequency":
					prefix = "HSK" if self.group_mode == "hsk" else "Frequency level"
					label = f"{prefix} {idx + 1}"
					if self.group_mode == "frequency_level":
						start_rank, end_rank = _FREQUENCY_LEVEL_RANGES[idx]
						label += f" · ranks {start_rank:,}–{end_rank:,}"
					total_in_bucket = self.level_totals.get(idx + 1, 1)
				else:
					start_rank = idx * self.bucket_size + 1
					end_rank = min((idx + 1) * self.bucket_size, self.max_rank)
					label = f"Freq Rank: {start_rank} - {end_rank}"
					total_in_bucket = self.bucket_size
				
				total_in_bucket = max(1, total_in_bucket)
				
				pct_known = (count / total_in_bucket) * 100.0
				pct_total = ((count + unrev_count) / total_in_bucket) * 100.0
				
				avg_r = stats.get('avg_retrievability', 0)
				avg_s = stats.get('avg_stability', 0)
				
				cov_k = stats.get('coverage_known', 0)
				cov_t = stats.get('coverage_total', 0)
				recency_text = ""
				if self.color_by_recency:
					ages = stats.get('introduction_ages', [])
					recency_text = f"Introduced today: {ages.count(0)}<br>"
					if None in ages:
						recency_text += f"Unknown introduction date: {ages.count(None)}<br>"
				
				tooltip_text = (
					f"<b>{label}</b><br>"
					f"Known: {count} ({pct_known:.1f}%)<br>"
					f"{recency_text}"
					f"Including Unreviewed: {count + unrev_count} ({pct_total:.1f}%)<br>"
					f"Avg Retrievability: {avg_r:.1f}%<br>"
					f"Avg Stability: {avg_s:.1f} days<br>"
					f"Coverage (Known): +{cov_k:.3g}%<br>"
					f"Coverage (Known + New): +{cov_t:.3g}%<br>"
					f"Simulated Gain: +{stats.get('coverage_sim', 0):.3g}%"
				)
				break
		
		if tooltip_text:
			# Skip the first-show animation for this tooltip, then restore Qt's settings.
			fade_enabled = QApplication.isEffectEnabled(Qt.UIEffect.UI_FadeTooltip)
			animate_enabled = QApplication.isEffectEnabled(Qt.UIEffect.UI_AnimateTooltip)
			try:
				QApplication.setEffectEnabled(Qt.UIEffect.UI_FadeTooltip, False)
				QApplication.setEffectEnabled(Qt.UIEffect.UI_AnimateTooltip, False)
				QToolTip.showText(global_position, tooltip_text, self, rect.toAlignedRect())
			finally:
				QApplication.setEffectEnabled(Qt.UIEffect.UI_FadeTooltip, fade_enabled)
				QApplication.setEffectEnabled(Qt.UIEffect.UI_AnimateTooltip, animate_enabled)
			return True
		QToolTip.hideText()
		return False

	def paintEvent(self, event):
		painter = QPainter(self)
		painter.setRenderHint(QPainter.RenderHint.Antialiasing)
		w = self.width()
		h = self.height()
		fm = painter.fontMetrics()
		line_h = fm.height()
		padding = 12
		palette = self.palette()
		background = palette.window().color()
		text_color = palette.windowText().color()
		dark = background.lightness() < 128
		plot_color = background.darker(110 if dark else 103)
		grid_color = QColor(text_color)
		grid_color.setAlpha(32)
		studied_color = QColor("#5c9eff")
		unreviewed_color = QColor("#f2c94c")
		simulated_color = QColor("#b05ac3" if dark else "#9c27b0")
		painter.fillRect(self.rect(), background)
		painter.setPen(text_color)
		title = {"frequency": "Words by frequency", "hsk": "Words by HSK level", "frequency_level": "Words by frequency level"}[self.group_mode]
		painter.drawText(padding, padding + fm.ascent(), title)

		legend_x = padding
		legend_y = padding + line_h + 10
		studied_legend = (("Studied", studied_color),)
		if self.color_by_recency:
			gradient = QLinearGradient()
			for age in range(366):
				gradient.setColorAt(age / 365, self._recency_color(age))
			studied_legend = (("Introduced: today → 365+ days", gradient),)
			if any(None in stats.get('introduction_ages', []) for stats in self.bucket_stats_list):
				studied_legend += (("Unknown date", self._recency_color(None)),)
		for label, color in studied_legend + (("Unreviewed", unreviewed_color), ("Simulated", simulated_color)):
			swatch_w = 96 if isinstance(color, QLinearGradient) else 10
			entry_w = swatch_w + 6 + fm.horizontalAdvance(label)
			if legend_x > padding and legend_x + entry_w > w - padding:
				legend_x = padding
				legend_y += line_h + 6
			if isinstance(color, QLinearGradient):
				color.setStart(legend_x, 0)
				color.setFinalStop(legend_x + swatch_w, 0)
			painter.fillRect(QRectF(legend_x, legend_y + (line_h - 10) / 2, swatch_w, 10), QBrush(color))
			painter.drawText(legend_x + swatch_w + 6, legend_y + fm.ascent(), label)
			legend_x += entry_w + 22

		left = max(58, fm.horizontalAdvance("100%") + 20)
		top = legend_y + line_h * 2 + 18
		bottom = h - line_h * 2 - padding - 14
		if self.group_mode == "frequency_level":
			bottom -= line_h
		graph_w = w - left - padding
		graph_h = bottom - top
		self.bar_rects = []
		if graph_w <= 0 or graph_h <= 0:
			return
		if self.plot_size != (graph_w, graph_h):
			self.plot_size = (graph_w, graph_h)
			self.plot_size_changed.emit()
		plot_rect = QRectF(left, top, graph_w, graph_h)
		painter.fillRect(plot_rect, plot_color)
		painter.drawText(left, top - 12, "Studied words (%)")
		for value in (0, 25, 50, 75, 100):
			y = top + graph_h * (1 - value / 100)
			painter.setPen(QPen(grid_color, 1))
			painter.drawLine(QPointF(left, y), QPointF(left + graph_w, y))
			painter.setPen(text_color)
			label = f"{value}%"
			painter.drawText(left - 10 - fm.horizontalAdvance(label), int(y + (fm.ascent() - fm.descent()) / 2), label)

		num_buckets = len(self.bucket_counts)
		if not num_buckets:
			return
		bar_width = graph_w / num_buckets
		painter.save()
		painter.setClipRect(plot_rect)
		painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
		for i, count in enumerate(self.bucket_counts):
			total = self.level_totals.get(i + 1, 1) if self.group_mode != "frequency" else self.bucket_size
			total = max(1, total)
			unreviewed = self.unreviewed_counts[i] if i < len(self.unreviewed_counts) else 0
			simulated = self.simulated_counts[i] if i < len(self.simulated_counts) else 0
			x = left + round(i * bar_width)
			next_x = left + round((i + 1) * bar_width)
			draw_width = next_x - x
			bar_bottom = float(bottom)
			parts = [(count, studied_color), (simulated, simulated_color), (unreviewed, unreviewed_color)]
			if self.color_by_recency:
				ages = self.bucket_stats_list[i].get('introduction_ages', [])
				ages = sorted(ages, key=lambda age: float('inf') if age is None else age, reverse=True)
				parts[:1] = [(1, self._recency_color(age)) for age in ages]
			stacked = 0
			for amount, color in parts:
				stacked += amount
				bar_top = bottom - stacked / total * graph_h
				if self.color_by_recency:
					bar_top = round(bar_top)
				bar_h = bar_bottom - bar_top
				bar_bottom = bar_top
				if bar_h > 0:
					painter.fillRect(QRectF(x, bar_bottom, draw_width, bar_h), color)
			self.bar_rects.append((QRectF(x, top, draw_width, graph_h), i))
		painter.restore()
		painter.setPen(text_color)
		tick_y = bottom + fm.ascent() + 10
		if self.group_mode != "frequency":
			axis_label = "HSK level" if self.group_mode == "hsk" else "Frequency level"
			prefix = "HSK" if self.group_mode == "hsk" else "Level"
			for i in range(num_buckets):
				label = f"{prefix} {i + 1}" if bar_width > fm.horizontalAdvance(f"{prefix} 6") + 8 else str(i + 1)
				x = left + (i + 0.5) * bar_width - fm.horizontalAdvance(label) / 2
				painter.drawText(int(x), tick_y, label)
				if self.group_mode == "frequency_level":
					start_rank, end_rank = _FREQUENCY_LEVEL_RANGES[i]
					range_label = f"{max(1, start_rank - 1):,}–{end_rank:,}"
					x = left + (i + 0.5) * bar_width - fm.horizontalAdvance(range_label) / 2
					painter.drawText(int(x), tick_y + line_h, range_label)
		else:
			axis_label = f"Frequency rank · {self.bucket_size:,} words per bucket"
			end_label = f"{self.max_rank:,}"
			end_x = left + graph_w - fm.horizontalAdvance(end_label)
			min_gap = max(72, fm.horizontalAdvance(end_label) + 20)
			step = max(1, math.ceil(num_buckets / max(1, graph_w // min_gap)))
			previous_right = left - 12
			for i in range(0, num_buckets, step):
				label = f"{i * self.bucket_size + 1:,}"
				label_w = fm.horizontalAdvance(label)
				x = left + i * bar_width - (label_w / 2 if i else 0)
				if x < previous_right + 12 or x + label_w > end_x - 12:
					continue
				painter.drawText(int(x), tick_y, label)
				previous_right = x + label_w
			painter.drawText(end_x, tick_y, end_label)
		axis_label = fm.elidedText(axis_label, Qt.TextElideMode.ElideRight, graph_w)
		painter.drawText(left + (graph_w - fm.horizontalAdvance(axis_label)) // 2, h - padding - fm.descent(), axis_label)

class NewWordsDialog(QDialog):
	def __init__(self, parent=None, card_type_mode="hanzi-define"):
		super().__init__(parent)
		self.setWindowTitle("Top New Words")
		self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
		self.resize(800, 600)
		self.layout = QVBoxLayout()
		self.setLayout(self.layout)

		controls = QHBoxLayout()
		controls.addWidget(QLabel("Card type"))
		self.combo_card_type = QComboBox()
		self.combo_card_type.addItem("Define", "hanzi-define")
		self.combo_card_type.addItem("Pronounce", "hanzi-pronounce")
		self.combo_card_type.setCurrentIndex(1 if card_type_mode == "hanzi-pronounce" else 0)
		controls.addWidget(self.combo_card_type)
		controls.addStretch()
		self.layout.addLayout(controls)

		self.table_stack = QStackedWidget()
		self.layout.addWidget(self.table_stack, 1)

		self.btn_load = QPushButton("Load 100 More")
		self.btn_load.clicked.connect(self.load_more)
		self.layout.addWidget(self.btn_load)

		self.close_btn = QPushButton("Close")
		self.close_btn.clicked.connect(self.accept)
		self.layout.addWidget(self.close_btn)
		
		self.all_words = get_all_words()
		self.batch_size = 100
		self.word_lists = {}
		col = mw.col
		self.words_by_note = {nid: col.get_note(nid)['word'] for nid in col.find_notes("note:chinese-word")}
		self.collection_words = set(self.words_by_note.values())
		self.combo_card_type.currentIndexChanged.connect(self.show_word_list)
		self.show_word_list()

	def show_word_list(self):
		card_type = self.combo_card_type.currentData()
		if card_type in self.word_lists:
			table, _, _, offset = self.word_lists[card_type]
			self.table_stack.setCurrentWidget(table)
			self._update_load_button(offset)
			return

		excluded_words, present_words = self._get_card_type_state(card_type)
		table = QTableWidget()
		table.setColumnCount(5)
		table.setHorizontalHeaderLabels(["Rank", "Word", "Pinyin", "Meaning", "Status"])
		table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
		self.table_stack.addWidget(table)
		self.table_stack.setCurrentWidget(table)
		self.word_lists[card_type] = (table, excluded_words, present_words, 0)
		self.load_more()

	def _get_card_type_state(self, card_type):
		col = mw.col
		query = f"note:chinese-word card:{card_type}"
		excluded_ids = set(col.find_cards(f"{query} (is:learn OR is:review OR is:suspended)"))
		excluded_words = set()
		present_words = {}
		for cid in col.find_cards(query):
			card = col.get_card(cid)
			word = self.words_by_note.get(card.nid)
			if word is None:
				continue
			if cid in excluded_ids:
				excluded_words.add(word)
			elif word not in present_words:
				present_words[word] = col.decks.name(card.did)
		return excluded_words, present_words

	def load_more(self):
		card_type = self.combo_card_type.currentData()
		table, excluded_words, present_words, offset = self.word_lists[card_type]
		missing_card_status = f"No {self.combo_card_type.currentText()} Card"
		count = 0
		row_start = table.rowCount()
		
		while count < self.batch_size and offset < len(self.all_words):
			word = self.all_words[offset]
			offset += 1
			
			if word in excluded_words:
				continue
				
			status = present_words.get(word)
			if status is None:
				status = missing_card_status if word in self.collection_words else "Not in Collection"
			hsk, defs, pinyin, rank, freq_weight, freq_level = get_word_data(word)
			
			row = row_start + count
			table.insertRow(row)
			
			table.setItem(row, 0, QTableWidgetItem(str(rank)))
			table.setItem(row, 1, QTableWidgetItem(word))
			table.setItem(row, 2, QTableWidgetItem(pinyin or ""))
			table.setItem(row, 3, QTableWidgetItem(defs or ""))
			table.setItem(row, 4, QTableWidgetItem(status))
			
			count += 1

		self.word_lists[card_type] = (table, excluded_words, present_words, offset)
		self._update_load_button(offset)

	def _update_load_button(self, offset):
		has_more = offset < len(self.all_words)
		self.btn_load.setEnabled(has_more)
		self.btn_load.setText("Load 100 More" if has_more else "No More Words")

class HistoryGraph(QWidget):
	SERIES = (
		("Frequency Coverage (Active)", "#5c9eff"),
		("Weighted (Active)", "#e91e63"),
		("Frequency Coverage (Inc. Suspended)", "#45bfa0"),
		("Weighted (Inc. Suspended)", "#f2c94c"),
	)

	def __init__(self, parent=None):
		super().__init__(parent)
		self.setMouseTracking(True)
		self.data_history = [] # list of (timestamp_sec, *series_values)
		self.setMinimumHeight(300)
		self.hover_idx = -1
		self.plot_rect = QRectF()
		self.visible_series = [True, True, False, False]
		self.show_time = False

	def set_data(self, history, *, show_time=False):
		self.data_history = history
		self.show_time = show_time
		self.hover_idx = -1
		QToolTip.hideText()
		self.update()

	def set_series_visible(self, index, visible):
		self.visible_series[index] = visible
		self.hover_idx = -1
		QToolTip.hideText()
		self.update()

	def mouseMoveEvent(self, event):
		if not self.data_history or self.plot_rect.isEmpty() or not any(self.visible_series):
			return
		
		p = event.position()
		x = p.x()
		if not self.plot_rect.contains(p):
			if self.hover_idx != -1:
				self.hover_idx = -1
				QToolTip.hideText()
				self.update()
			return

		ratio = (x - self.plot_rect.left()) / self.plot_rect.width()
		target_ts = self.data_history[0][0] + ratio * (self.data_history[-1][0] - self.data_history[0][0])
		idx = min(bisect_left(self.data_history, (target_ts,)), len(self.data_history) - 1)
		if idx > 0 and target_ts - self.data_history[idx - 1][0] <= self.data_history[idx][0] - target_ts:
			idx -= 1
		
		if idx != self.hover_idx:
			self.hover_idx = idx
			self.update()
			
			ts, *values = self.data_history[idx]
			date_format = '%d %b %Y %H:%M' if self.show_time else '%d %b %Y'
			date_str = datetime.datetime.fromtimestamp(ts).strftime(date_format)
			
			tooltip_text = f"<b>{date_str}</b>" + "".join(
				f"<br>{label}: {value:.3g}%"
				for (label, _), value, visible in zip(self.SERIES, values, self.visible_series)
				if visible
			)
			QToolTip.showText(event.globalPosition().toPoint(), tooltip_text, self)

	def leaveEvent(self, event):
		self.hover_idx = -1
		QToolTip.hideText()
		self.update()
		super().leaveEvent(event)

	def paintEvent(self, event):
		painter = QPainter(self)
		painter.setRenderHint(QPainter.RenderHint.Antialiasing)
		
		w = self.width()
		h = self.height()
		fm = painter.fontMetrics()
		margin_left = max(60, fm.horizontalAdvance("100%") + 20)
		margin_bottom = fm.height() * 2 + 24
		margin_right = 20
		margin_top = fm.height() + 16
		
		graph_w = w - margin_left - margin_right
		graph_h = h - margin_bottom - margin_top
		
		background = self.palette().window().color()
		text_color = self.palette().windowText().color()
		grid_color = QColor(text_color)
		grid_color.setAlpha(32)
		painter.fillRect(self.rect(), background)
		self.plot_rect = QRectF(margin_left, margin_top, graph_w, graph_h)
		if self.plot_rect.isEmpty():
			return
		painter.fillRect(self.plot_rect, background.darker(110 if background.lightness() < 128 else 103))
		painter.setPen(text_color)
		painter.drawText(margin_left, margin_top - 10, "Coverage (%)")
		
		# Draw axes
		painter.setPen(QPen(grid_color, 1))
		painter.drawLine(margin_left, margin_top, margin_left, int(h - margin_bottom)) # Y axis
		painter.drawLine(margin_left, int(h - margin_bottom), int(w - margin_right), int(h - margin_bottom)) # X axis
		
		# Y axis labels
		painter.setPen(text_color)
		for i in (0, 25, 50, 75, 100):
			y = h - margin_bottom - (i / 100.0) * graph_h
			painter.drawText(QRectF(0, y - fm.height() / 2, margin_left - 10, fm.height()), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, f"{i}%")
			painter.setPen(QPen(grid_color, 1))
			painter.drawLine(margin_left, int(y), int(w - margin_right), int(y))
			painter.setPen(text_color)

		if not self.data_history:
			return

		# Create paths
		paths = [QPainterPath() for _ in self.SERIES]
		
		start_ts = self.data_history[0][0]
		end_ts = self.data_history[-1][0]
		duration = end_ts - start_ts or 1
		
		def get_pt(i, val):
			ts = self.data_history[i][0]
			x = margin_left + ((ts - start_ts) / duration) * graph_w
			y = h - margin_bottom - (val / 100.0) * graph_h
			return QPointF(x, y)

		for index, path in enumerate(paths):
			path.moveTo(get_pt(0, self.data_history[0][index + 1]))
			for i in range(1, len(self.data_history)):
				path.lineTo(get_pt(i, self.data_history[i][index + 1]))
			
		# Draw the suspended-inclusive curves first so they are behind the active curves.
		for index in (2, 3, 0, 1):
			if self.visible_series[index]:
				painter.setPen(QPen(QColor(self.SERIES[index][1]), 2))
				painter.drawPath(paths[index])

		painter.setPen(text_color)
		date_format = '%d %b %H:%M' if self.show_time else '%d %b %Y'
		label_width = fm.horizontalAdvance(datetime.datetime.fromtimestamp(end_ts).strftime(date_format))
		tick_count = max(1, min(6, graph_w // (2 * label_width + 16) + 1))
		indices = sorted({round(i * (len(self.data_history) - 1) / max(1, tick_count - 1)) for i in range(tick_count)})
		for i in indices:
			ts = self.data_history[i][0]
			label = datetime.datetime.fromtimestamp(ts).strftime(date_format)
			label_w = fm.horizontalAdvance(label)
			x = margin_left + ((ts - start_ts) / duration) * graph_w
			x = max(margin_left, min(x - label_w / 2, w - margin_right - label_w))
			painter.drawText(int(x), h - margin_bottom + fm.ascent() + 10, label)
		painter.drawText(margin_left + (graph_w - fm.horizontalAdvance("Date")) // 2, h - 12, "Date")

		# Hover line
		if self.hover_idx >= 0:
			ts, *values = self.data_history[self.hover_idx]
			x = margin_left + ((ts - start_ts) / duration) * graph_w
			painter.setPen(QPen(text_color, 1, Qt.PenStyle.DashLine))
			painter.drawLine(int(x), margin_top, int(x), int(h - margin_bottom))
			
			# Draw dots only for visible curves, in the same order as the paths.
			painter.setPen(Qt.PenStyle.NoPen)
			for index in (2, 3, 0, 1):
				if self.visible_series[index]:
					y = h - margin_bottom - (values[index] / 100.0) * graph_h
					painter.setBrush(QBrush(QColor(self.SERIES[index][1])))
					painter.drawEllipse(QPointF(x, y), 4, 4)


def _get_known_words(col, query, retrievabilities=None):
	known = {}
	for cid in col.find_cards(query):
		card = col.get_card(cid)
		word = card.note()['word']
		r = retrievabilities.get(cid) if retrievabilities is not None else None
		if r is None:
			r = col.card_stats_data(cid).fsrs_retrievability or 0.0
			if retrievabilities is not None:
				retrievabilities[cid] = r
		s = card.memory_state.stability if getattr(card, 'memory_state', None) else 0.0
		previous = known.get(word)
		# Keep the strongest recall; break ties using stability.
		if previous is None or (r, s) > (previous['r'], previous['s']):
			known[word] = {'r': r, 's': s}
	return known


def _get_word_mass(word):
	val = get_frequency_weight(word)
	return 0.0 if val is None else max(val, 1e-9)


class HistoryDialog(QDialog):
	def __init__(self, parent=None, card_type_mode="hanzi-define"):
		super().__init__(parent)
		self.setWindowTitle("Comprehension History")
		self.resize(1000, 600)
		self.setWindowFlags(self.windowFlags() | Qt.WindowType.WindowMinMaxButtonsHint)
		
		self.card_type_mode = card_type_mode
		self.history_cache = {}
		
		layout = QVBoxLayout()
		self.setLayout(layout)
		layout.setContentsMargins(16, 16, 16, 16)
		layout.setSpacing(20)
		controls = QHBoxLayout()
		controls.addWidget(QLabel("Card type"))
		self.combo_card_type = QComboBox()
		self.combo_card_type.addItem("Define", "hanzi-define")
		self.combo_card_type.addItem("Pronounce", "hanzi-pronounce")
		self.combo_card_type.setCurrentIndex(1 if card_type_mode == "hanzi-pronounce" else 0)
		controls.addWidget(self.combo_card_type)
		controls.addStretch()
		self.range_buttons = QButtonGroup(self)
		self.range_buttons.setExclusive(True)
		for label, days in (("All History", 0), ("Past Year", 365), ("Past Month", 30), ("Past Week", 7)):
			button = QPushButton(label)
			button.setCheckable(True)
			self.range_buttons.addButton(button, days)
			button.setChecked(days == 0)
			controls.addWidget(button)
		layout.addLayout(controls)
		self.graph = HistoryGraph()
		legend = QGridLayout()
		for index, (label, color) in enumerate(self.graph.SERIES):
			checkbox = QCheckBox(label)
			checkbox.setChecked(self.graph.visible_series[index])
			checkbox.setStyleSheet(
				f"QCheckBox::indicator {{ width:16px; height:16px; border:1px solid {color}; image:none; }}"
				f"QCheckBox::indicator:checked {{ background-color:{color}; }}"
				"QCheckBox::indicator:unchecked { background-color:transparent; }"
			)
			checkbox.toggled.connect(lambda checked, index=index: self.graph.set_series_visible(index, checked))
			legend.addWidget(checkbox, index % 2, index // 2)
		legend.setColumnStretch(2, 1)
		layout.addLayout(legend)
		
		self.lbl_status = QLabel()
		self.lbl_status.setAlignment(Qt.AlignmentFlag.AlignCenter)
		self.lbl_status.setWordWrap(True)
		self.lbl_status.setVisible(False)
		layout.addWidget(self.lbl_status)
		
		self.graph_stack = QStackedWidget()
		self.loading_label = QLabel()
		self.loading_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
		self.loading_label.setWordWrap(True)
		loading_font = self.loading_label.font()
		loading_font.setPointSizeF(loading_font.pointSizeF() * 1.3)
		self.loading_label.setFont(loading_font)
		self.graph_stack.addWidget(self.loading_label)
		self.graph_stack.addWidget(self.graph)
		layout.addWidget(self.graph_stack, 1)
		
		self.close_btn = QPushButton("Close")
		self.close_btn.clicked.connect(self.accept)
		layout.addWidget(self.close_btn, 0, Qt.AlignmentFlag.AlignRight)
		
		self.history_timer = QTimer(self)
		self.history_timer.setSingleShot(True)
		self.history_timer.timeout.connect(self.calculate_history)
		self.combo_card_type.currentIndexChanged.connect(self.refresh_history)
		self.range_buttons.buttonClicked.connect(self.refresh_history)
		self.finished.connect(self.clear_history_cache)
		self.refresh_history()

	def clear_history_cache(self):
		self.history_timer.stop()
		self.history_cache.clear()

	def refresh_history(self):
		self.history_timer.stop()
		self.card_type_mode = self.combo_card_type.currentData()
		cached = self.history_cache.get(self.card_type_mode)
		if cached is not None:
			self.show_history(*cached[self.range_buttons.checkedId()])
			return
		self.graph.set_data([])
		self.lbl_status.setVisible(False)
		self.loading_label.setText("Loading history... (this may take a moment)")
		self.graph_stack.setCurrentWidget(self.loading_label)
		self.history_timer.start(100)

	def show_history(self, history_points, missing_reviews, missing_cards):
		self.graph.set_data(history_points, show_time=self.range_buttons.checkedId() in (30, 7))
		self.graph_stack.setCurrentWidget(self.graph)
		self.lbl_status.setText(
			f"Weighted history is incomplete. Reviews without FSRS memory states: {missing_reviews:,}; "
			f"affected cards: {missing_cards:,}."
		)
		self.lbl_status.setVisible(missing_reviews > 0)

	def calculate_history(self):
		col = mw.col
		
		# Build mappings: CID -> Word, Word -> Weight
		cid_to_word = {}
		word_weights = {} # word -> weight
		active_cids = set() # currently active (not suspended)
		
		query = f"note:chinese-word card:{self.card_type_mode}"
		for cid in col.find_cards(query):
			card = col.get_card(cid)
			note = card.note()
			w = note['word']
			weight = get_frequency_weight(w)
			if weight:
				word_weights[w] = weight
				cid_to_word[card.id] = w
				if card.queue != -1:
					active_cids.add(card.id)
					
		total_mass = get_total_frequency_mass()
		if not total_mass:
			self.loading_label.setText("No frequency data available.")
			return

		# Fetch review IDs and card IDs.
		raw_reviews = col.db.all("SELECT id, cid FROM revlog ORDER BY id")
		
		# Match Anki's reconstructed FSRS states to the original log entries.
		reviews_by_card = {}
		for review in raw_reviews:
			if review[1] in cid_to_word:
				reviews_by_card.setdefault(review[1], []).append(review)
		relevant_reviews = []
		retrievabilities = {}
		for cid, reviews in reviews_by_card.items():
			stats = col.card_stats_data(cid)
			retrievabilities[cid] = stats.fsrs_retrievability or 0.0
			params = stats.fsrs_params
			decay = params[20] if len(params) >= 21 else (0.5 if params else 0.1542)
			for (rid, _), entry in zip(reviews, reversed(stats.revlog), strict=True):
				# Match Anki's reset and scheduling-review rules, including Grade Now.
				is_reset = entry.review_kind == 4 and entry.ease == 0
				studied = entry.button_chosen > 0 and not (entry.review_kind == 3 and entry.ease == 0)
				if not studied and not is_reset:
					continue
				stability = entry.memory_state.stability if entry.HasField('memory_state') else 0.0
				relevant_reviews.append((rid, cid, studied, stability, decay))
		relevant_reviews.sort(key=lambda review: review[0])
				
		now_ts = int(time.time() * 1000)
		first_ts = relevant_reviews[0][0] if relevant_reviews else now_ts
		start_date = datetime.datetime.fromtimestamp(first_ts / 1000).date()
		
		# Simulation State
		# word_states: word -> { cid -> { 'stability': float, 'decay': float, 'last_seen': timestamp_ms } }
		word_states = {}
		
		# Each view holds its points and the missing states actually used by those points.
		history_views = {days: ([], set(), set()) for days in (0, 365, 30, 7)}
		
		rev_cursor = 0
		num_reviews = len(relevant_reviews)
		
		end_date = datetime.datetime.fromtimestamp(now_ts / 1000).date()
		
		# Use daily snapshots for long views, hourly for the month and 15-minute for the week.
		daily_samples = set()
		for day_offset in range((end_date - start_date).days):
			next_date = start_date + datetime.timedelta(days=day_offset + 1)
			day_limit_ms = int(datetime.datetime.combine(next_date, datetime.time.min).timestamp() * 1000)
			daily_samples.add(day_limit_ms - 1)
		year_start_ms = now_ts - 365 * 86400000
		month_start_ms = max(first_ts, now_ts - 30 * 86400000)
		first_hour_ms = math.ceil(month_start_ms / 3600000) * 3600000
		hourly_samples = set(range(first_hour_ms, now_ts, 3600000))
		week_start_ms = max(first_ts, now_ts - 7 * 86400000)
		first_quarter_hour_ms = math.ceil(week_start_ms / 900000) * 900000
		quarter_hour_samples = set(range(first_quarter_hour_ms, now_ts, 900000))

		for sample_ms in sorted(daily_samples | hourly_samples | quarter_hour_samples):
			sample_views = []
			if sample_ms in daily_samples:
				sample_views.append(history_views[0])
				if sample_ms >= year_start_ms:
					sample_views.append(history_views[365])
			if sample_ms in hourly_samples:
				sample_views.append(history_views[30])
			if sample_ms in quarter_hour_samples:
				sample_views.append(history_views[7])
			
			# Include earlier reviews when reconstructing the state at the sample time.
			while rev_cursor < num_reviews:
				rid, cid, studied, stability, decay = relevant_reviews[rev_cursor]
				if rid > sample_ms:
					break
				
				rev_cursor += 1
				
				w = cid_to_word[cid]
				if w not in word_states:
					word_states[w] = {}
				
				if studied:
					word_states[w][cid] = {'stability': stability, 'decay': decay, 'last_seen': rid}
				else:
					if cid in word_states[w]:
						del word_states[w][cid]
						if not word_states[w]:
							del word_states[w]
			
			# Calculate coverage at this sample time.
			day_basic_active_mass = 0.0
			day_basic_all_mass = 0.0
			day_weighted_active_mass = 0.0
			day_weighted_all_mass = 0.0
			
			# We only sum up words that have at least one valid card state
			for w, cards in word_states.items():
				if not cards: 
					continue
					
				w_mass = word_weights[w]
				day_basic_all_mass += w_mass
				
				# Check if active
				has_active = any(cid in active_cids for cid in cards)
				
				if has_active:
					day_basic_active_mass += w_mass
				
				# Retrievabilities
				max_r_active = 0.0
				max_r_all = 0.0
				
				for cid, c_state in cards.items():
					stability = c_state['stability']
					decay = c_state['decay']
					last_seen = c_state['last_seen']
					
					elapsed = (sample_ms - last_seen) / 86400000.0
					r_val = 0.0
					if stability > 0:
						factor = 0.9 ** (-1.0 / decay) - 1.0
						r_val = (1.0 + factor * elapsed / stability) ** -decay
					else:
						for _, missing_review_ids, missing_card_ids in sample_views:
							missing_review_ids.add(last_seen)
							missing_card_ids.add(cid)
					
					if r_val > max_r_all:
						max_r_all = r_val
						
					if cid in active_cids:
						if r_val > max_r_active:
							max_r_active = r_val
				
				day_weighted_active_mass += w_mass * max_r_active
				day_weighted_all_mass += w_mass * max_r_all

			basic_pct = min(100.0, (day_basic_active_mass / total_mass) * 100)
			basic_all_pct = min(100.0, (day_basic_all_mass / total_mass) * 100)
			weighted_active_pct = min(100.0, (day_weighted_active_mass / total_mass) * 100)
			weighted_all_pct = min(100.0, (day_weighted_all_mass / total_mass) * 100)
			
			ts_display = sample_ms / 1000.0
			point = (ts_display, basic_pct, weighted_active_pct, basic_all_pct, weighted_all_pct)
			for history_points, _, _ in sample_views:
				history_points.append(point)
			
		# Today's endpoint uses the main window's current-card rules.
		known_query = f"{query} (is:learn OR is:review)"
		known_active = _get_known_words(col, f"{known_query} -is:suspended", retrievabilities)
		known_all = _get_known_words(col, known_query, retrievabilities)
		basic_mass = sum(_get_word_mass(w) for w in known_active)
		basic_all_mass = sum(_get_word_mass(w) for w in known_all)
		weighted_active_mass = sum(_get_word_mass(w) * d['r'] for w, d in known_active.items())
		weighted_all_mass = sum(_get_word_mass(w) * d['r'] for w, d in known_all.items())
		current_point = (
			now_ts / 1000.0,
			basic_mass / total_mass * 100,
			weighted_active_mass / total_mass * 100,
			basic_all_mass / total_mass * 100,
			weighted_all_mass / total_mass * 100,
		)
		for history_points, _, _ in history_views.values():
			history_points.append(current_point)
		self.history_cache[self.card_type_mode] = {
			days: (points, len(missing_reviews), len(missing_cards))
			for days, (points, missing_reviews, missing_cards) in history_views.items()
		}
		self.show_history(*self.history_cache[self.card_type_mode][self.range_buttons.checkedId()])


class ChineseInfoDialog(QDialog):
	def __init__(self, parent=None):
		super().__init__(parent)
		self.setWindowTitle("Chinese Words Info")
		self.resize(1000, 600)
		self.setWindowFlags(self.windowFlags() | Qt.WindowType.WindowMinMaxButtonsHint)
		
		config = mw.addonManager.getConfig(__name__) or {}
		init_bucket_size = config.get('graph_bucket_size', 100)
		init_max_rank = config.get('graph_max_rank', 10000)
		self.first_reviews = None
		self.word_introductions = {}

		layout = QVBoxLayout()
		self.setLayout(layout)

		controls_layout = QHBoxLayout()
		layout.setContentsMargins(16, 16, 16, 16)
		layout.setSpacing(20)
		btn_new = QPushButton("View Top New Words")
		btn_new.clicked.connect(self.open_new_words)
		controls_layout.addWidget(btn_new)

		btn_hist = QPushButton("History Graph")
		btn_hist.clicked.connect(self.open_history)
		controls_layout.addWidget(btn_hist)
		controls_layout.addStretch()
		layout.addLayout(controls_layout)

		controls_layout = QHBoxLayout()
		controls_layout.addWidget(QLabel("Card type"))
		self.combo_card_type = QComboBox()
		self.combo_card_type.addItems(["Define", "Pronounce"])
		self.combo_card_type.setCurrentIndex(1 if config.get('graph_card_type') == 'hanzi-pronounce' else 0)
		self.combo_card_type.currentIndexChanged.connect(self.refresh_stats)
		controls_layout.addWidget(self.combo_card_type)
		controls_layout.addSpacing(12)
		controls_layout.addWidget(QLabel("Group by"))
		self.combo_group = QComboBox()
		self.combo_group.addItem("Frequency", "frequency")
		self.combo_group.addItem("HSK level", "hsk")
		self.combo_group.addItem("Frequency level", "frequency_level")
		self.combo_group.setCurrentIndex(max(0, self.combo_group.findData(config.get('graph_group_by', 'frequency'))))
		self.combo_group.currentIndexChanged.connect(self.refresh_stats)
		controls_layout.addWidget(self.combo_group)
		controls_layout.addSpacing(12)
		self.check_unreviewed = QCheckBox("Show unreviewed")
		self.check_unreviewed.setChecked(config.get('graph_show_unreviewed', False))
		self.check_unreviewed.stateChanged.connect(self.refresh_stats)
		controls_layout.addWidget(self.check_unreviewed)
		self.check_recency = QCheckBox("Color by introduction date")
		self.check_recency.setChecked(config.get('graph_color_by_recency', False))
		self.check_recency.setToolTip("First recorded review of each word for the selected card type. Days follow Anki's rollover. White today, sky blue at 1 day, pure blue at 7 days, dark navy at 365+ days; gray if unknown.")
		self.check_recency.toggled.connect(self.refresh_stats)
		controls_layout.addWidget(self.check_recency)
		controls_layout.addStretch()
		layout.addLayout(controls_layout)

		controls_layout = QHBoxLayout()
		self.lbl_bucket = QLabel("Bucket size")
		controls_layout.addWidget(self.lbl_bucket)
		self.spin_bucket = QSpinBox()
		self.spin_bucket.setRange(1, 5000)
		self.spin_bucket.setSingleStep(10)
		self.spin_bucket.setValue(init_bucket_size)
		self.spin_bucket.valueChanged.connect(self.schedule_refresh)
		controls_layout.addWidget(self.spin_bucket)
		self.check_auto_square = QCheckBox("Auto square cells")
		self.check_auto_square.setChecked(config.get('graph_auto_square_cells', False))
		self.check_auto_square.setToolTip("Adjust bucket size to make each word's cell approximately square when the graph is resized. Frequency grouping only.")
		self.check_auto_square.toggled.connect(self.refresh_stats)
		controls_layout.addWidget(self.check_auto_square)

		self.lbl_rank = QLabel("Max rank")
		controls_layout.addWidget(self.lbl_rank)
		self.spin_max_rank = QSpinBox()
		self.spin_max_rank.setRange(100, 1000000)
		self.spin_max_rank.setSingleStep(1000)
		self.spin_max_rank.setValue(init_max_rank)
		self.spin_max_rank.valueChanged.connect(self.schedule_refresh)
		controls_layout.addWidget(self.spin_max_rank)
		
		self.lbl_sim = QLabel("Simulate words")
		controls_layout.addWidget(self.lbl_sim)
		self.spin_sim = QSpinBox()
		self.spin_sim.setRange(0, 5000)
		self.spin_sim.setSingleStep(50)
		self.spin_sim.setValue(config.get('graph_simulate_words', 0))
		self.spin_sim.valueChanged.connect(self.schedule_refresh)
		controls_layout.addWidget(self.spin_sim)
		controls_layout.addWidget(QLabel("Spread"))
		self.slider_spread = QSlider(Qt.Orientation.Horizontal)
		self.slider_spread.setRange(0, 100)
		self.slider_spread.setValue(config.get('graph_simulation_spread', 0))
		self.slider_spread.setFixedWidth(120)
		self.slider_spread.setAccessibleName("Simulation spread")
		self.slider_spread.setToolTip("0% selects the next unknown words in rank order. Higher values spread them across later frequency ranks, including ranks beyond the visible graph.")
		controls_layout.addWidget(self.slider_spread)
		self.lbl_spread_value = QLabel(f"{self.slider_spread.value()}%")
		self.lbl_spread_value.setMinimumWidth(self.lbl_spread_value.fontMetrics().horizontalAdvance("100%"))
		controls_layout.addWidget(self.lbl_spread_value)
		self.slider_spread.valueChanged.connect(lambda value: self.lbl_spread_value.setText(f"{value}%"))
		self.slider_spread.valueChanged.connect(self.schedule_refresh)
		for spin in (self.spin_bucket, self.spin_max_rank, self.spin_sim):
			spin.setGroupSeparatorShown(True)
		input_width = self.spin_max_rank.sizeHint().width()
		for spin in (self.spin_bucket, self.spin_max_rank, self.spin_sim):
			spin.setFixedWidth(input_width)
		controls_layout.addStretch()
		layout.addLayout(controls_layout)

		self.stats_label = QLabel("Calculating...")
		self.stats_label.setTextFormat(Qt.TextFormat.RichText)
		self.stats_label.setWordWrap(True)
		self.stats_label.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
		layout.addWidget(self.stats_label)

		self.graph = FrequencyGraph()
		layout.addWidget(self.graph, 1)

		close_btn = QPushButton("Close")
		close_btn.clicked.connect(self.accept)
		layout.addWidget(close_btn, 0, Qt.AlignmentFlag.AlignRight)
		
		self.debounce_timer = QTimer()
		self.debounce_timer.setSingleShot(True)
		self.debounce_timer.setInterval(400) 
		self.debounce_timer.timeout.connect(self.refresh_stats)
		self.auto_bucket_timer = QTimer(self)
		self.auto_bucket_timer.setSingleShot(True)
		self.auto_bucket_timer.setInterval(150)
		self.auto_bucket_timer.timeout.connect(self.update_auto_bucket)
		self.graph.plot_size_changed.connect(self.schedule_auto_bucket)
		self.finished.connect(self.save_settings)

		self.refresh_stats()

	def save_settings(self):
		self.auto_bucket_timer.stop()
		for spin in (self.spin_bucket, self.spin_max_rank, self.spin_sim):
			spin.interpretText()
		self.debounce_timer.stop()
		config = mw.addonManager.getConfig(__name__) or {}
		config.update({
			'graph_card_type': 'hanzi-pronounce' if self.combo_card_type.currentIndex() == 1 else 'hanzi-define',
			'graph_group_by': self.combo_group.currentData(),
			'graph_show_unreviewed': self.check_unreviewed.isChecked(),
			'graph_color_by_recency': self.check_recency.isChecked(),
			'graph_bucket_size': self.spin_bucket.value(),
			'graph_auto_square_cells': self.check_auto_square.isChecked(),
			'graph_max_rank': self.spin_max_rank.value(),
			'graph_simulate_words': self.spin_sim.value(),
			'graph_simulation_spread': self.slider_spread.value(),
		})
		mw.addonManager.writeConfig(__name__, config)

	def open_new_words(self):
		use_pronounce = self.combo_card_type.currentIndex() == 1
		card_type_mode = "hanzi-pronounce" if use_pronounce else "hanzi-define"
		dlg = NewWordsDialog(self, card_type_mode)
		dlg.exec()

	def open_history(self):
		use_pronounce = self.combo_card_type.currentIndex() == 1
		card_type_mode = "hanzi-pronounce" if use_pronounce else "hanzi-define"
		dlg = HistoryDialog(self, card_type_mode)
		dlg.exec()

	def schedule_refresh(self):
		self.debounce_timer.start()

	def schedule_auto_bucket(self):
		if self.check_auto_square.isChecked() and self.combo_group.currentData() == "frequency":
			self.auto_bucket_timer.start()

	def update_auto_bucket(self):
		if (not self.check_auto_square.isChecked() or self.combo_group.currentData() != "frequency"
			or self.debounce_timer.isActive() or self.graph.plot_size is None):
			return
		width, height = self.graph.plot_size
		max_rank = self.spin_max_rank.value()
		bucket_size = min(range(self.spin_bucket.minimum(), self.spin_bucket.maximum() + 1),
			key=lambda size: abs(math.log(width * size / (height * math.ceil(max_rank / size)))))
		if bucket_size != self.spin_bucket.value():
			blocked = self.spin_bucket.blockSignals(True)
			self.spin_bucket.setValue(bucket_size)
			self.spin_bucket.blockSignals(blocked)
			self.refresh_stats(reuse_data=True)

	def _get_word_introductions(self, card_type):
		if card_type not in self.word_introductions:
			col = mw.col
			if self.first_reviews is None:
				self.first_reviews = dict(col.db.all(
					"SELECT cid, MIN(id) FROM revlog "
					"WHERE ease > 0 AND NOT (type = 3 AND factor = 0) GROUP BY cid"
				))
			introductions = {}
			for cid in col.find_cards(f"note:chinese-word card:{card_type}"):
				first_review = self.first_reviews.get(cid)
				if first_review is not None:
					word = col.get_card(cid).note()['word']
					introductions[word] = min(introductions.get(word, first_review), first_review)
			self.word_introductions[card_type] = introductions
		return self.word_introductions[card_type]

	def refresh_stats(self, *, reuse_data=False):
		self.debounce_timer.stop()
		col = mw.col
		use_pronounce = self.combo_card_type.currentIndex() == 1
		show_unreviewed = self.check_unreviewed.isChecked()
		group_mode = self.combo_group.currentData()
		show_levels = group_mode != "frequency"
		bucket_size = self.spin_bucket.value()
		max_rank_cutoff = self.spin_max_rank.value()
		sim_new_count = self.spin_sim.value()

		self.spin_bucket.setVisible(not show_levels)
		self.check_auto_square.setVisible(not show_levels)
		self.spin_bucket.setEnabled(not self.check_auto_square.isChecked() or show_levels)
		self.spin_max_rank.setVisible(not show_levels)
		self.lbl_bucket.setVisible(not show_levels)
		self.lbl_rank.setVisible(not show_levels)
		level_totals = {}
		if group_mode == "hsk":
			level_totals = get_hsk_counts()
		elif group_mode == "frequency_level":
			level_totals = {level: end - start + 1 for level, (start, end) in enumerate(_FREQUENCY_LEVEL_RANGES, 1)}
		self.graph.set_group_mode(group_mode, level_totals)
		if not show_levels:
			self.graph.set_config(bucket_size, max_rank_cutoff)

		card_type = "hanzi-pronounce" if use_pronounce else "hanzi-define"
		query_base = f"note:chinese-word card:{card_type} -is:suspended"
		query_known = f"{query_base} (is:learn OR is:review)"
		
		self.graph.color_by_recency = self.check_recency.isChecked()
		if not reuse_data:
			# Gather known words stats
			known = _get_known_words(col, query_known)
			introductions = self._get_word_introductions(card_type)
			day_ms = 86_400_000
			next_day_ms = col.sched.day_cutoff * 1000
			day_start_ms = next_day_ms - day_ms
			introduction_ages = {
				word: (next_day_ms - 1 - timestamp) // day_ms
				for word, timestamp in introductions.items()
				if word in known and timestamp < next_day_ms
			}
			introduced_today = sum(age == 0 for age in introduction_ages.values())
			introduced_per_day = sum(age < 7 for age in introduction_ages.values()) / 7

			# Gather unreviewed words independently of graph visibility.
			unreviewed_words = set()
			for cid in col.find_cards(query_base):
				card = col.get_card(cid)
				note = card.note()
				w = note['word']
				if w not in known:
					unreviewed_words.add(w)

			# Simulate learning new words
			simulated_words = set()
			if sim_new_count > 0:
				simulated_words = _simulate_new_words(known, sim_new_count, self.slider_spread.value())
			today_val = _calc_interval_gain(day_start_ms)
			self.graph_inputs = (
				known, introduction_ages, unreviewed_words, simulated_words,
				today_val, introduced_today, introduced_per_day,
			)
		(
			known, introduction_ages, unreviewed_words, simulated_words,
			today_val, introduced_today, introduced_per_day,
		) = self.graph_inputs
		get_mass = _get_word_mass

		total_mass = get_total_frequency_mass()
		basic_mass = sum(get_mass(w) for w in known)
		sim_mass = sum(get_mass(w) for w in simulated_words)
		
		# Assume simulated words are known with retrievability 0.9 (freshly learned)
		retrieval_mass = sum(get_mass(w) * (d['r'] or 0) for w, d in known.items())
		retrieval_mass_sim = retrieval_mass + (sim_mass * 0.9)

		basic_perc = (basic_mass / total_mass * 100) if total_mass else 0
		basic_perc_w_sim = ((basic_mass + sim_mass) / total_mass * 100) if total_mass else 0
		
		retrieval_perc = (retrieval_mass / total_mass * 100) if total_mass else 0
		retrieval_perc_sim = (retrieval_mass_sim / total_mass * 100) if total_mass else 0

		max_rank_found = 0
		
		bucket_counts = {}
		unreviewed_bucket_counts = {}
		simulated_bucket_counts = {}  
		
		# bucket stats: idx -> {stats}
		bucket_stats = {} 
		
		def get_bucket_stats(idx):
			if idx not in bucket_stats:
				bucket_stats[idx] = {'sum_r': 0.0, 'sum_s': 0.0, 'count_known': 0, 'mass_known': 0.0, 'mass_total': 0.0, 'mass_sim': 0.0}
			return bucket_stats[idx]

		if show_levels:
			get_level = get_hsk_level if group_mode == "hsk" else get_frequency_level
			for word, d in known.items():
				lvl = get_level(word)
				if lvl and 1 <= lvl <= 6:
					b_idx = lvl - 1
					s = get_bucket_stats(b_idx)
					bucket_counts[b_idx] = bucket_counts.get(b_idx, 0) + 1
					if self.graph.color_by_recency:
						s.setdefault('introduction_ages', []).append(introduction_ages.get(word))
					
					s['sum_r'] += (d['r'] or 0) * 100
					s['sum_s'] += d['s'] or 0
					s['count_known'] += 1
					
					w_mass = get_mass(word)
					s['mass_known'] += w_mass
					s['mass_total'] += w_mass

			for word in unreviewed_words:
				lvl = get_level(word)
				if lvl and 1 <= lvl <= 6:
					b_idx = lvl - 1
					s = get_bucket_stats(b_idx)
					s['count_unreviewed'] = s.get('count_unreviewed', 0) + 1
					if word not in simulated_words:
						unreviewed_bucket_counts[b_idx] = unreviewed_bucket_counts.get(b_idx, 0) + 1

					w_mass = get_mass(word)
					s['mass_total'] += w_mass

			if simulated_words:
				for word in simulated_words:
					lvl = get_level(word)
					if lvl and 1 <= lvl <= 6:
						b_idx = lvl - 1
						s = get_bucket_stats(b_idx)
						simulated_bucket_counts[b_idx] = simulated_bucket_counts.get(b_idx, 0) + 1
						w_mass = get_mass(word)
						s['mass_sim'] += w_mass
			
			total_buckets_needed = 6
			
		else:
			# Freq Rank Mode
			for word, d in known.items():
				rank = get_frequency_rank(word)
				if rank:
					max_rank_found = max(max_rank_found, rank)
					if rank <= max_rank_cutoff:
						b_idx = (rank - 1) // bucket_size
						s = get_bucket_stats(b_idx)
						bucket_counts[b_idx] = bucket_counts.get(b_idx, 0) + 1
						if self.graph.color_by_recency:
							s.setdefault('introduction_ages', []).append(introduction_ages.get(word))
						
						s['sum_r'] += (d['r'] or 0) * 100
						s['sum_s'] += d['s'] or 0
						s['count_known'] += 1
						
						w_mass = get_mass(word)
						s['mass_known'] += w_mass
						s['mass_total'] += w_mass

			for word in unreviewed_words:
				rank = get_frequency_rank(word)
				if rank:
					max_rank_found = max(max_rank_found, rank)
					if rank <= max_rank_cutoff:
						b_idx = (rank - 1) // bucket_size
						s = get_bucket_stats(b_idx)
						s['count_unreviewed'] = s.get('count_unreviewed', 0) + 1
						if word not in simulated_words:
							unreviewed_bucket_counts[b_idx] = unreviewed_bucket_counts.get(b_idx, 0) + 1

						w_mass = get_mass(word)
						s['mass_total'] += w_mass
			
			if simulated_words:
				for word in simulated_words:
					rank = get_frequency_rank(word)
					if rank:
						if rank <= max_rank_cutoff:
							b_idx = (rank - 1) // bucket_size
							s = get_bucket_stats(b_idx)
							simulated_bucket_counts[b_idx] = simulated_bucket_counts.get(b_idx, 0) + 1
							w_mass = get_mass(word)
							s['mass_sim'] += w_mass

			total_buckets_needed = math.ceil(max_rank_cutoff / bucket_size)
		
		data_list = [0] * total_buckets_needed
		unrev_list = [0] * total_buckets_needed
		sim_list = [0] * total_buckets_needed
		stats_list = []

		for idx in range(total_buckets_needed):
			count = bucket_counts.get(idx, 0)
			data_list[idx] = count
			
			unrev = unreviewed_bucket_counts.get(idx, 0)
			if show_unreviewed:
				unrev_list[idx] = unrev
				
			sim = simulated_bucket_counts.get(idx, 0)
			sim_list[idx] = sim
			
			s = bucket_stats.get(idx, {'sum_r':0, 'sum_s':0, 'count_known':0, 'mass_known':0, 'mass_total':0, 'mass_sim':0})
			c_known = s['count_known']
			avg_r = (s['sum_r'] / c_known) if c_known else 0
			avg_s = (s['sum_s'] / c_known) if c_known else 0
			cov_k = (s['mass_known'] / total_mass * 100) if total_mass else 0
			cov_t = (s['mass_total'] / total_mass * 100) if total_mass else 0
			cov_sim = (s['mass_sim'] / total_mass * 100) if total_mass else 0
			
			stats_list.append({
				'introduction_ages': s.get('introduction_ages', []),
				'count_unreviewed': s.get('count_unreviewed', 0),
				'avg_retrievability': avg_r, 
				'avg_stability': avg_s,
				'coverage_known': cov_k,
				'coverage_total': cov_t,
				'coverage_sim': cov_sim
			})
		
		self.graph.set_data(data_list, unrev_list if show_unreviewed else None, sim_list, stats_list)
		
		labels = ("Frequency coverage", "Recall-weighted", "Words studied", "Today's interval gain")
		values = (f"{basic_perc:.3g}%", f"{retrieval_perc:.3g}%", f"{len(known):,}", f"{today_val:+,.0f} days")
		rows = [labels, tuple(f"<span style='font-size:large'>{value}</span>" for value in values)]
		if sim_new_count > 0:
			rows.append((
				f"+{basic_perc_w_sim - basic_perc:.3g}% → {basic_perc_w_sim:.3g}%",
				f"+{retrieval_perc_sim - retrieval_perc:.3g}% → {retrieval_perc_sim:.3g}%",
				f"+{len(simulated_words):,} simulated", "",
			))
		info_text = "<table width='100%' cellspacing='0' cellpadding='0'>"
		for row in rows:
			info_text += "<tr>" + "".join(f"<td width='{100 / len(labels):.3f}%'>{cell}</td>" for cell in row) + "</tr>"
		info_text += "</table>"
		if not show_levels:
			info_text += f"<p style='margin-top:6px; margin-bottom:0'>Highest rank: {max_rank_found:,} · Graph limit: {max_rank_cutoff:,}</p>"
		ranked_ages = []
		for word, age in introduction_ages.items():
			if age >= 7:
				continue
			rank = get_frequency_rank(word)
			if rank is not None and rank <= max_rank_cutoff:
				ranked_ages.append(age)
		ranked_today = ranked_ages.count(0)
		ranked_per_day = len(ranked_ages) / 7

		info_text += f"""
		<p style='margin-top:14px; margin-bottom:4px'><b>Introductions</b></p>
		<table width='472' cellspacing='0' cellpadding='3' style='border-collapse:collapse'>
			<tr><td width='38%'></td><th width='39%' align='left'>Within Max rank ({max_rank_cutoff:,})</th>
				<th width='23%' align='left'>All ranks</th></tr>
		"""
		intro_rows = (
			("Introduced today", f"{ranked_today:,}", f"{introduced_today:,}"),
			("Introduced per day (7d)", f"{ranked_per_day:,.1f}", f"{introduced_per_day:,.1f}"),
		)
		for label, ranked_value, all_value in intro_rows:
			cells = (label, *(f"<span style='font-size:large'>{value}</span>" for value in (ranked_value, all_value)))
			info_text += "<tr>" + "".join(f"<td style='border-top:1px solid #777'>{cell}</td>" for cell in cells) + "</tr>"
		info_text += "</table>"
		self.stats_label.setText(info_text)
		if not reuse_data:
			self.schedule_auto_bucket()

def _calc_interval_gain(start_ms, *, match_card_stats=False):
	col = mw.col
	chinese_cids = set(col.find_cards("note:chinese-word"))
	if not chinese_cids:
		return 0.0

	query = (
		"SELECT cid, ivl, lastIvl FROM revlog "
		"WHERE id > ? AND ease > 0 AND NOT (type = 3 AND factor = 0)"
	)

	def to_days(interval):
		if interval < 0:
			return -interval / 86400.0
		if match_card_stats:
			# Anki's card stats cap positive intervals at the signed 32-bit seconds limit.
			return min(interval * 86400, 2_147_483_647) / 86400.0
		return float(interval)

	total_gain = 0.0
	for cid, ivl, last_ivl in col.db.all(query, start_ms):
		if cid in chinese_cids:
			total_gain += to_days(ivl) - to_days(last_ivl)
	return total_gain


def on_info():
	mw.chinese_info_dialog = ChineseInfoDialog(mw)
	mw.chinese_info_dialog.exec()

def _get_card_retrievability(stats):
	if stats.HasField('fsrs_retrievability'):
		return stats.fsrs_retrievability
	return None


def on_card_will_show(card):
	if card.note_type()['name'] != "chinese-word":
		return
	stats = mw.col.card_stats_data(card.id)
	r_before = _get_card_retrievability(stats)
	if card.type == CARD_TYPE_NEW:
		r_before = 0.0
	_pre_review_retrievabilities[card.id] = r_before


def on_collection_operation(changes, initiator):
	global _session_gain
	if mw.col and changes.card and initiator is not mw.reviewer:
		_session_gain = _calc_interval_gain(_session_start_ms, match_card_stats=True)


def on_card_reviewed(reviewer, card, ease):
	if card.note_type()['name'] != "chinese-word":
		return
	note = card.note()
	word = note['word']
	freq_weight = get_frequency_weight(word) or 0
	r_before = _pre_review_retrievabilities.pop(card.id, None)
	stats = mw.col.card_stats_data(card.id)
	r_after = _get_card_retrievability(stats)

	delta_days = 0.0
	if stats.revlog:
		review = stats.revlog[0]
		if review.button_chosen > 0 and not (review.review_kind == 3 and review.ease == 0):
			delta_days = (review.interval - review.last_interval) / 86400.0
	
	global _session_gain
	_session_gain += delta_days
	
	total_mass = get_total_frequency_mass()
	change_text = "unavailable"
	if total_mass and r_before is not None and r_after is not None:
		delta = freq_weight * (r_after - r_before)
		comprehension_change = delta / total_mass
		if comprehension_change == 0:
			change_text = "0 (0%)"
		else:
			sign = "+" if comprehension_change > 0 else "-"
			change_text = (
				f"{sign}1 / {readable_number(1 / abs(comprehension_change))} "
				f"({comprehension_change * 100:+#.2g}%)"
			)

	tooltip(f"Comprehension change: {change_text}<br>Days Gained: {delta_days:+.0f} (Session: {_session_gain:+.0f})")

def readable_number(x):
	if x > 1_000_000_000:
		return f'{round(x / 1_000_000_000)}bil'
	if x > 1_000_000:
		return f'{round(x / 1_000_000)}mil'
	if x > 1_000:
		return f'{round(x / 1_000)}k'
	return round(x)

def add_tools_menu():
	menu = mw.form.menuTools
	act1 = QAction("Update all Chinese words", mw)
	act1.triggered.connect(on_update_all)
	menu.addAction(act1)
	act2 = QAction("Chinese words info", mw)
	act2.setShortcut("Ctrl+G")
	act2.triggered.connect(on_info)
	menu.addAction(act2)

gui_hooks.main_window_did_init.append(add_tools_menu)
gui_hooks.reviewer_did_show_question.append(on_card_will_show)
gui_hooks.reviewer_did_answer_card.append(on_card_reviewed)
gui_hooks.operation_did_execute.append(on_collection_operation)

setup_duplicate_warning()
