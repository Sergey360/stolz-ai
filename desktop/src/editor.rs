//! Multiline GPUI composer. Byte offsets are private. System input uses UTF-16.
use gpui::{prelude::*, *};
use std::ops::Range;
use unicode_segmentation::UnicodeSegmentation;

pub enum Edit {
    Changed,
    Submit,
    TooLong,
}

pub struct Editor {
    pub focus: FocusHandle,
    pub value: String,
    pub hint: String,
    pub scale: f32,
    pub enabled: bool,
    caret: usize,
    anchor: usize,
    ime: Option<Range<usize>>,
    layout: Option<Layout>,
    scroll: Pixels,
    reveal: bool,
    dragging: bool,
    before: Vec<(String, usize)>,
    after: Vec<(String, usize)>,
}

struct Layout {
    bounds: Bounds<Pixels>,
    line_h: Pixels,
    rows: Vec<WrappedLine>,
}

fn to_byte(text: &str, position: usize) -> usize {
    let mut remaining = position;
    for (offset, ch) in text.char_indices() {
        if remaining < ch.len_utf16() {
            return offset;
        }
        remaining -= ch.len_utf16();
    }
    text.len()
}

fn to_utf16(text: &str, index: usize) -> usize {
    text[..index].encode_utf16().count()
}

fn byte_range(text: &str, span: Range<usize>) -> Range<usize> {
    to_byte(text, span.start)..to_byte(text, span.end.max(span.start))
}

fn previous(s: &str, start: usize) -> usize {
    s[..start]
        .grapheme_indices(true)
        .next_back()
        .map(|(i, _)| i)
        .unwrap_or(0)
}

fn next(s: &str, start: usize) -> usize {
    start + s[start..].graphemes(true).next().map_or(0, str::len)
}

impl Layout {
    fn height(&self) -> Pixels {
        self.rows
            .iter()
            .fold(px(0.), |h, line| h + line.size(self.line_h).height)
    }

    fn pos(&self, mut offset: usize) -> Point<Pixels> {
        let mut y = px(0.);
        for line in &self.rows {
            if offset <= line.len() {
                let p = line
                    .position_for_index(offset, self.line_h)
                    .unwrap_or_default();
                return point(p.x, y + p.y);
            }
            offset -= line.len() + 1;
            y += line.size(self.line_h).height;
        }
        point(px(0.), y)
    }

    fn index(&self, mut p: Point<Pixels>) -> usize {
        if p.y < px(0.) {
            return 0;
        }
        let mut start = 0;
        for line in &self.rows {
            let h = line.size(self.line_h).height;
            if p.y < h {
                let offset = line
                    .closest_index_for_position(p, self.line_h)
                    .unwrap_or_else(|i| i);
                return start + offset.min(line.len());
            }
            p.y -= h;
            start += line.len() + 1;
        }
        start.saturating_sub(1)
    }
}

impl EventEmitter<Edit> for Editor {}

impl Editor {
    pub fn new(cx: &App) -> Self {
        Self {
            focus: cx.focus_handle().tab_stop(true),
            value: String::new(),
            hint: String::new(),
            scale: 1.,
            enabled: false,
            caret: 0,
            anchor: 0,
            ime: None,
            layout: None,
            scroll: px(0.),
            reveal: true,
            dragging: false,
            before: Vec::new(),
            after: Vec::new(),
        }
    }

    pub fn composing(&self) -> bool {
        self.ime.is_some()
    }

    pub fn load(&mut self, text: String, cx: &mut Context<Self>) {
        self.before.clear();
        self.after.clear();
        self.ime = None;
        self.value = text;
        self.caret = self.value.len();
        self.anchor = self.caret;
        self.scroll = px(0.);
        self.reveal = true;
        self.layout = None;
        cx.notify();
    }

    fn selection(&self) -> Range<usize> {
        self.caret.min(self.anchor)..self.caret.max(self.anchor)
    }

    fn move_to(&mut self, offset: usize, extend: bool, w: &mut Window, cx: &mut Context<Self>) {
        self.caret = self.value.floor_char_boundary(offset.min(self.value.len()));
        if !extend {
            self.anchor = self.caret;
        }
        self.reveal = true;
        w.notify_text_selection_changed(&self.focus);
        cx.notify();
    }

    fn index(&self, pos: Point<Pixels>) -> Option<usize> {
        let layout = self.layout.as_ref()?;
        let i = layout.index(pos - layout.bounds.origin + point(px(0.), self.scroll));
        Some(self.value.floor_char_boundary(i.min(self.value.len())))
    }

    fn changed(&mut self, w: &mut Window, cx: &mut Context<Self>) {
        self.reveal = true;
        self.layout = None;
        w.notify_text_input_changed(&self.focus);
        cx.emit(Edit::Changed);
        cx.notify();
    }

    fn insert(
        &mut self,
        span: Option<Range<usize>>,
        new_text: &str,
        w: &mut Window,
        cx: &mut Context<Self>,
    ) {
        if !self.enabled {
            return;
        }
        let range = span
            .map(|s| byte_range(&self.value, s))
            .or_else(|| self.ime.clone())
            .unwrap_or_else(|| self.selection());
        if new_text.len() > 256_000 {
            cx.emit(Edit::TooLong);
            return;
        }
        let normalized = new_text.replace("\r\n", "\n").replace('\r', "\n");
        if self.value[..range.start].chars().count()
            + normalized.chars().count()
            + self.value[range.end..].chars().count()
            > 64_000
        {
            cx.emit(Edit::TooLong);
            return;
        }
        if self.ime.is_none() {
            if self.before.len() >= 64 {
                self.before.remove(0);
            }
            self.before.push((self.value.clone(), self.caret));
            self.after.clear();
        }
        self.value.replace_range(range.clone(), &normalized);
        self.caret = range.start + normalized.len();
        self.anchor = self.caret;
        self.ime = None;
        self.changed(w, cx);
    }

    fn key(&mut self, event: &KeyDownEvent, w: &mut Window, cx: &mut Context<Self>) {
        if !self.enabled || self.ime.is_some() {
            return;
        }
        let mods = event.keystroke.modifiers;
        let command = if cfg!(target_os = "macos") {
            mods.platform
        } else {
            mods.control
        };
        let shift = mods.shift;
        let key = event.keystroke.key.as_str();
        let selection = self.selection();
        if command && !mods.alt {
            match key {
                "a" => {
                    self.anchor = 0;
                    self.move_to(self.value.len(), true, w, cx);
                }
                "c" | "x" => {
                    if !selection.is_empty() {
                        cx.write_to_clipboard(ClipboardItem::new_string(
                            self.value[selection].to_owned(),
                        ));
                        if key == "x" {
                            self.insert(None, "", w, cx)
                        }
                    }
                }
                "v" => {
                    if let Some(text) = cx.read_from_clipboard().and_then(|v| v.text()) {
                        self.insert(None, &text, w, cx);
                    }
                }
                "y" | "z" => {
                    let (from, to) = if key == "z" && !shift {
                        (&mut self.before, &mut self.after)
                    } else {
                        (&mut self.after, &mut self.before)
                    };
                    if let Some((old, caret)) = from.pop() {
                        to.push((std::mem::replace(&mut self.value, old), self.caret));
                        self.anchor = caret;
                        self.caret = caret;
                        self.changed(w, cx);
                    }
                }
                "enter" => {
                    if !event.is_held {
                        cx.emit(Edit::Submit);
                    }
                }
                "home" | "end" => self.move_to(
                    if key == "home" { 0 } else { self.value.len() },
                    shift,
                    w,
                    cx,
                ),
                _ => return,
            }
        } else if !mods.alt && !mods.platform && !mods.control {
            match key {
                "backspace" | "delete" => {
                    if selection.is_empty() {
                        self.anchor = if key == "backspace" {
                            previous(&self.value, self.caret)
                        } else {
                            next(&self.value, self.caret)
                        };
                    }
                    if self.anchor != self.caret {
                        self.insert(None, "", w, cx)
                    }
                }
                "enter" => self.insert(None, "\n", w, cx),
                "left" | "right" => {
                    let i = match (key, !shift && !selection.is_empty()) {
                        ("left", true) => selection.start,
                        ("right", true) => selection.end,
                        ("left", _) => previous(&self.value, self.caret),
                        _ => next(&self.value, self.caret),
                    };
                    self.move_to(i, shift, w, cx);
                }
                "home" | "end" => {
                    let i = if key == "home" {
                        self.value[..self.caret].rfind('\n').map_or(0, |p| p + 1)
                    } else {
                        self.value[self.caret..]
                            .find('\n')
                            .map_or(self.value.len(), |i| self.caret + i)
                    };
                    self.move_to(i, shift, w, cx);
                }
                "up" | "down" => {
                    if let Some(layout) = &self.layout {
                        let p = layout.pos(self.caret)
                            + point(px(0.), layout.line_h * if key == "up" { -0.5 } else { 1.5 });
                        self.move_to(layout.index(p), shift, w, cx);
                    }
                }
                _ => return,
            }
        } else {
            return;
        }
        w.prevent_default();
        cx.stop_propagation();
    }
}

impl EntityInputHandler for Editor {
    fn accepts_text_input(&self, _: &mut Window, _: &mut Context<Self>) -> bool {
        self.enabled
    }
    fn text_for_range(
        &mut self,
        r: Range<usize>,
        adjusted: &mut Option<Range<usize>>,
        _: &mut Window,
        _: &mut Context<Self>,
    ) -> Option<String> {
        let span = byte_range(&self.value, r);
        *adjusted = Some(to_utf16(&self.value, span.start)..to_utf16(&self.value, span.end));
        Some(self.value[span].into())
    }
    fn text_length_utf16(&mut self, _: &mut Window, _: &mut Context<Self>) -> Option<usize> {
        Some(self.value.encode_utf16().count())
    }
    fn selected_text_range(
        &mut self,
        _: bool,
        _: &mut Window,
        _: &mut Context<Self>,
    ) -> Option<UTF16Selection> {
        let r = self.selection();
        Some(UTF16Selection {
            range: to_utf16(&self.value, r.start)..to_utf16(&self.value, r.end),
            reversed: self.caret < self.anchor,
        })
    }
    fn set_selected_text_range(&mut self, r: Range<usize>, w: &mut Window, cx: &mut Context<Self>) {
        let s = byte_range(&self.value, r);
        self.anchor = s.start;
        self.move_to(s.end, true, w, cx)
    }
    fn marked_text_range(&self, _: &mut Window, _: &mut Context<Self>) -> Option<Range<usize>> {
        self.ime
            .as_ref()
            .map(|r| to_utf16(&self.value, r.start)..to_utf16(&self.value, r.end))
    }
    fn unmark_text(&mut self, w: &mut Window, cx: &mut Context<Self>) {
        self.ime = None;
        self.changed(w, cx)
    }
    fn replace_text_in_range(
        &mut self,
        r: Option<Range<usize>>,
        text: &str,
        w: &mut Window,
        cx: &mut Context<Self>,
    ) {
        self.insert(r, text, w, cx)
    }
    fn replace_and_mark_text_in_range(
        &mut self,
        r: Option<Range<usize>>,
        text: &str,
        selection: Option<Range<usize>>,
        w: &mut Window,
        cx: &mut Context<Self>,
    ) {
        if !self.enabled {
            return;
        }
        let begin = r
            .as_ref()
            .map(|r| to_byte(&self.value, r.start))
            .or_else(|| self.ime.as_ref().map(|r| r.start))
            .unwrap_or_else(|| self.selection().start);
        let range = r
            .clone()
            .map(|r| byte_range(&self.value, r))
            .or_else(|| self.ime.clone())
            .unwrap_or_else(|| self.selection());
        if text.len() > 256_000
            || self.value[..range.start].chars().count()
                + text.chars().count()
                + self.value[range.end..].chars().count()
                > 64_000
        {
            cx.emit(Edit::TooLong);
            return;
        }
        self.insert(r, text, w, cx);
        let end = self.caret;
        if end < begin || !self.value.is_char_boundary(begin) {
            return;
        }
        self.ime = (end > begin).then_some(begin..end);
        if let Some(span) = selection {
            let bytes = byte_range(&self.value[begin..end], span);
            self.anchor = begin + bytes.start;
            self.caret = begin + bytes.end;
        }
    }
    fn bounds_for_range(
        &mut self,
        r: Range<usize>,
        _: Bounds<Pixels>,
        _: &mut Window,
        _: &mut Context<Self>,
    ) -> Option<Bounds<Pixels>> {
        let layout = self.layout.as_ref()?;
        let span = byte_range(&self.value, r);
        let a = layout.pos(span.start);
        let b = layout.pos(span.end);
        let pos = layout.bounds.origin + a - point(px(0.), self.scroll);
        Some(Bounds::new(
            pos,
            size((b.x - a.x).max(px(1.)), layout.line_h),
        ))
    }
    fn character_index_for_point(
        &mut self,
        p: Point<Pixels>,
        _: &mut Window,
        _: &mut Context<Self>,
    ) -> Option<usize> {
        self.index(p).map(|i| to_utf16(&self.value, i))
    }
}

impl Editor {
    fn paint(&mut self, bounds: Bounds<Pixels>, w: &mut Window, cx: &mut Context<Self>) {
        let empty = self.value.is_empty();
        let body: SharedString = if empty {
            self.hint.clone()
        } else {
            self.value.clone()
        }
        .into();
        let style = w.text_style();
        let range = self.ime.clone().unwrap_or_else(|| self.selection());
        let mut runs = Vec::new();
        for (start, end, select) in [
            (0, range.start, false),
            (range.start, range.end, true),
            (range.end, body.len(), false),
        ] {
            if start == end {
                continue;
            }
            runs.push(TextRun {
                len: end - start,
                font: style.font(),
                color: if empty {
                    rgb(0x98b1aa).into()
                } else if select {
                    rgb(0x101918).into()
                } else {
                    style.color
                },
                background_color: select.then(|| rgb(0xb8e6d9).into()),
                underline: None,
                strikethrough: None,
            });
        }
        let line_h = px(22. * self.scale);
        let width = (bounds.size.width - px(3.)).max(px(8.));
        let Ok(shaped) =
            w.text_system()
                .shape_text(body, px(15. * self.scale), &runs, Some(width), None)
        else {
            return;
        };
        let layout = Layout {
            bounds,
            line_h,
            rows: shaped.into_vec(),
        };
        let cursor = layout.pos(self.caret);
        if self.reveal {
            if cursor.y < self.scroll {
                self.scroll = cursor.y
            }
            if cursor.y + line_h > self.scroll + bounds.size.height {
                self.scroll = cursor.y + line_h - bounds.size.height
            }
            self.reveal = false;
        }
        self.scroll = self
            .scroll
            .clamp(px(0.), (layout.height() - bounds.size.height).max(px(0.)));
        let top = bounds.origin - point(px(0.), self.scroll);
        let mut pos = top;
        for row in &layout.rows {
            let dy = row.size(line_h).height;
            if pos.y > bounds.bottom() {
                break;
            }
            if pos.y + dy > bounds.top() {
                let _ = row.paint_background(pos, line_h, TextAlign::Left, None, w, cx);
                let _ = row.paint(pos, line_h, TextAlign::Left, None, w, cx);
            }
            pos.y += dy;
        }
        if self.focus.is_focused(w) && self.enabled && self.caret == self.anchor {
            w.paint_quad(fill(
                Bounds::new(top + cursor, size(px(1.6), line_h)),
                rgb(0x62e0bd),
            ));
        }
        self.layout = Some(layout);
    }
}

impl Render for Editor {
    fn render(&mut self, _: &mut Window, cx: &mut Context<Self>) -> impl IntoElement {
        let me = cx.entity();
        div()
            .id("entry")
            .size_full()
            .overflow_hidden()
            .track_focus(&self.focus)
            .tab_stop(true)
            .role(Role::MultilineTextInput)
            .aria_label(self.hint.clone())
            .aria_placeholder(self.hint.clone())
            .aria_value(self.value.clone())
            .cursor(CursorStyle::IBeam)
            .on_key_down(cx.listener(Self::key))
            .on_mouse_down(
                MouseButton::Left,
                cx.listener(|this, e: &MouseDownEvent, w, cx| {
                    w.focus(&this.focus, cx);
                    if let Some(i) = this.index(e.position) {
                        this.move_to(i, e.modifiers.shift, w, cx);
                        this.dragging = true;
                    }
                }),
            )
            .on_mouse_move(cx.listener(|this, e: &MouseMoveEvent, w, cx| {
                if this.dragging
                    && e.pressed_button == Some(MouseButton::Left)
                    && let Some(i) = this.index(e.position)
                {
                    this.move_to(i, true, w, cx)
                }
            }))
            .on_mouse_up(
                MouseButton::Left,
                cx.listener(|this, _, _, _| this.dragging = false),
            )
            .on_mouse_up_out(
                MouseButton::Left,
                cx.listener(|this, _, _, _| this.dragging = false),
            )
            .on_scroll(cx.listener(|this, e: &ScrollEvent, _, cx| {
                this.scroll -= e.delta.pixel_delta(px(22. * this.scale)).y;
                this.reveal = false;
                cx.notify();
                cx.stop_propagation();
            }))
            .child(
                canvas(
                    |_, _, _| (),
                    move |bounds, _, w, cx| {
                        let handle = me.read(cx).focus.clone();
                        w.handle_input(&handle, ElementInputHandler::new(bounds, me.clone()), cx);
                        me.update(cx, |field, cx| field.paint(bounds, w, cx));
                    },
                )
                .size_full(),
            )
    }
}

#[cfg(test)]
mod tests {
    use super::{byte_range, next, previous, to_byte, to_utf16};
    #[test]
    fn russian_emoji_and_combining_marks() {
        let text = "а😊е\u{301}\nж";
        assert_eq!(&text[byte_range(text, 1..3)], "😊");
        assert_eq!(to_byte(text, 2), 2);
        let n = next(text, next(text, 0));
        assert_eq!(to_utf16(text, n), 3);
        assert_eq!(previous(text, next(text, n)), n);
        assert_eq!(&text[n..next(text, n)], "е\u{301}");
        assert_eq!(to_byte(text, 9999), text.len());
    }
}
