//! A deliberately inert Markdown view. Remote assets and HTML never reach the OS.
use pulldown_cmark::{Event, Options, Parser, Tag, TagEnd};

#[derive(Debug, PartialEq)]
pub enum Block {
    Text(String),
    Heading(String),
    Code(String),
    Row(Vec<String>, bool),
    Link(String),
}

pub fn web_link(value: &str) -> Option<url::Url> {
    if value.len() > 2048
        || value
            .chars()
            .any(|c| c.is_control() || c.is_whitespace() || c == '\\')
    {
        return None;
    }
    let (scheme, rest) = value.split_once("://")?;
    if !(scheme.eq_ignore_ascii_case("https") || scheme.eq_ignore_ascii_case("http"))
        || rest.is_empty()
        || rest.starts_with('/')
        || rest.split(['/', '?', '#']).next()?.contains('@')
    {
        return None;
    }
    let url = url::Url::parse(value).ok()?;
    if !url.has_host() || !url.username().is_empty() || url.password().is_some() {
        return None;
    }
    Some(url)
}

pub fn parse(input: &str) -> Vec<Block> {
    let mut output = Vec::new();
    let mut buf = String::new();
    let mut row = Vec::new();
    let mut head = false;
    let mut code = false;
    let mut image = 0_usize;
    let mut links = Vec::new();
    let flush = |out: &mut Vec<Block>, buf: &mut String| {
        if !buf.trim().is_empty() {
            out.push(Block::Text(buf.trim().to_owned()));
        }
        buf.clear();
    };
    for event in Parser::new_ext(input, Options::ENABLE_TABLES) {
        match event {
            Event::Start(Tag::Image { .. }) => image += 1,
            Event::End(TagEnd::Image) => image = image.saturating_sub(1),
            _ if image != 0 => continue,
            Event::Start(Tag::Link { dest_url, .. }) => {
                if let Some(link) = web_link(&dest_url) {
                    let href = link.to_string();
                    if !links.contains(&href) && links.len() < 64 {
                        links.push(href);
                    }
                }
            }
            Event::Start(Tag::CodeBlock(_)) => {
                flush(&mut output, &mut buf);
                code = true;
            }
            Event::Start(Tag::Heading { .. }) => flush(&mut output, &mut buf),
            Event::Start(Tag::TableHead) => head = true,
            Event::End(TagEnd::TableHead | TagEnd::TableRow) => {
                output.push(Block::Row(std::mem::take(&mut row), head));
                head = false;
            }
            Event::End(TagEnd::TableCell) => {
                row.push(buf.trim().to_owned());
                buf.clear();
            }
            Event::End(TagEnd::Heading(_)) => {
                output.push(Block::Heading(buf.trim().to_owned()));
                buf.clear()
            }
            Event::End(TagEnd::CodeBlock) => {
                output.push(Block::Code(buf.trim_end_matches('\n').to_owned()));
                buf.clear();
                code = false;
            }
            Event::Start(Tag::Item) => {
                flush(&mut output, &mut buf);
                buf.push_str("• ");
            }
            Event::End(TagEnd::Item | TagEnd::Paragraph) => flush(&mut output, &mut buf),
            Event::Text(text) | Event::Code(text) => buf.push_str(&text),
            Event::HardBreak => buf.push('\n'),
            Event::SoftBreak if !code => buf.push(' '),
            _ => {}
        }
    }
    flush(&mut output, &mut buf);
    output.extend(links.into_iter().map(Block::Link));
    output
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn explicit_web_links_only() {
        for input in [
            "file:///tmp/report",
            "mailto:test@example.org",
            "https://x@y",
            "https://@x",
            "x://run",
            "http:abc",
            "//example.org",
            "https://x\\oops",
            "https:///x",
            "https://example.org\ta",
            "https://example.org/path with spaces",
        ] {
            assert!(web_link(input).is_none());
        }
        let data = parse("[Методика](https://example.org/report) [Код](file:///tmp/report)");
        assert_eq!(
            data,
            vec![
                Block::Text("Методика Код".to_owned()),
                Block::Link("https://example.org/report".to_owned())
            ]
        );
    }
    #[test]
    fn code_and_table_without_loading_attachments() {
        let blocks = parse(
            "# Итог\n\n| A | B |\n|---|---|\n| 1 | 2 |\n\n~~~rs\nok();\n~~~\n\n[Текст](file:///report) ![Hidden](https://example.org/i) <img src='http://example.org'>",
        );
        assert_eq!(
            blocks,
            vec![
                Block::Heading("Итог".into()),
                Block::Row(vec!["A".into(), "B".into()], true),
                Block::Row(vec!["1".into(), "2".into()], false),
                Block::Code("ok();".into()),
                Block::Text("Текст".into())
            ]
        );
    }
}
