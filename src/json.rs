use std::collections::BTreeMap;

use serde_json::Value;
use serde_json_borrow::Value as Borrowed;

use crate::{Error, Fingerprints, Hash, insert, matcher, named_query};

/// Select JSON objects at any depth by `field:<name>:<JSON value>`, or select
/// values by `path:<dotted-glob>` (numeric segments index arrays). Object keys
/// use TOML-style quoted segments. Object order and whitespace do not matter;
/// array order does. `item:<array>:<field>:<JSON value>` selects only top-level
/// objects in one root array, hashing a sorted multiset of canonical values,
/// without their indices. Empty matches have a stable, non-null hash.
pub fn fingerprint_json(source: &str, queries: &[impl AsRef<str>]) -> Result<Fingerprints, Error> {
    fingerprint_json_groups(source, &[queries]).map(|mut groups| groups.remove(0))
}

pub(crate) fn fingerprint_json_groups(
    source: &str,
    groups: &[&[impl AsRef<str>]],
) -> Result<Vec<Fingerprints>, Error> {
    // Item selectors walk just one array. Avoid allocating owned map keys and
    // strings for thousands of records that never contribute to a digest.
    let items_only = groups
        .iter()
        .all(|queries| queries.iter().all(|q| q.as_ref().starts_with("item:")));
    let root = if items_only {
        match serde_json::from_str::<Borrowed>(source) {
            Ok(root) => Document::Items(root),
            // The original deserializer owns diagnostics, including their positions.
            Err(_) => Document::Full(serde_json::from_str(source)?),
        }
    } else {
        Document::Full(serde_json::from_str(source)?)
    };
    let mut values = None;
    groups
        .iter()
        .map(|queries| {
            let mut results = Fingerprints::new();
            for raw in *queries {
                let raw = raw.as_ref();
                // '=' in JSON string values is not an alias separator.
                let (alias, query) = if raw.starts_with("field:")
                    || raw.starts_with("path:")
                    || raw.starts_with("item:")
                {
                    (None, raw)
                } else {
                    named_query(raw, false)?
                };
                let mut hash = Hash::new("json:values");
                if let Some(pattern) = query.strip_prefix("path:") {
                    if pattern.is_empty() {
                        return Err(invalid(raw));
                    }
                    let root = root.full();
                    if pattern.split('.').all(bare_segment) {
                        // Bare, literal segments have a unique canonical path. No glob
                        // compilation or inventory of unrelated siblings is necessary.
                        if let Some(value) = exact_path(root, pattern) {
                            add(&mut hash, pattern, value)?;
                        }
                    } else {
                        let glob = matcher(pattern, raw)?;
                        let values = values.get_or_insert_with(|| inventory(root));
                        for (path, value) in values.iter() {
                            if glob.is_match(path) {
                                add(&mut hash, path, value)?;
                            }
                        }
                    }
                } else if let Some(field) = query.strip_prefix("field:") {
                    let (field, expected) = field.split_once(':').ok_or_else(|| invalid(raw))?;
                    if field.is_empty() {
                        return Err(invalid(raw));
                    }
                    let expected: Value = serde_json::from_str(expected)?;
                    let values = values.get_or_insert_with(|| inventory(root.full()));
                    for (path, value) in values.iter() {
                        if value.as_object().and_then(|object| object.get(field)) == Some(&expected)
                        {
                            add(&mut hash, path, value)?;
                        }
                    }
                } else if let Some(item) = query.strip_prefix("item:") {
                    let (array, predicate) = item.split_once(':').ok_or_else(|| invalid(raw))?;
                    let (field, expected) =
                        predicate.split_once(':').ok_or_else(|| invalid(raw))?;
                    if array.is_empty() || field.is_empty() {
                        return Err(invalid(raw));
                    }
                    let expected: Value = serde_json::from_str(expected)?;
                    let mut selected = root.select(array, field, &expected, raw)?;
                    selected.sort();
                    hash = Hash::new("json:items");
                    for value in selected {
                        hash.field(&value);
                    }
                } else {
                    return Err(invalid(raw));
                }
                insert(
                    &mut results,
                    alias.unwrap_or(query).into(),
                    Some(hash.finish()),
                )?;
            }
            Ok(results)
        })
        .collect()
}
enum Document<'a> {
    Items(Borrowed<'a>),
    Full(Value),
}

// Borrowed objects are vectors (including repeated keys); serde_json::Value
// keeps the LAST value of a duplicate key, at every level.
fn member<'a, 's>(value: &'a Borrowed<'s>, key: &str) -> Option<&'a Borrowed<'s>> {
    value
        .as_object()?
        .as_vec()
        .iter()
        .rev()
        .find(|(k, _)| *k == key)
        .map(|(_, v)| v)
}

impl Document<'_> {
    fn full(&self) -> &Value {
        match self {
            Self::Full(root) => root,
            Self::Items(_) => unreachable!("non-item query"),
        }
    }

    fn select(
        &self,
        array: &str,
        field: &str,
        expected: &Value,
        raw: &str,
    ) -> Result<Vec<String>, Error> {
        let wrong_type = || Error::Query {
            query: raw.into(),
            reason: format!("item query root member {array:?} must be an array"),
        };
        let mut selected = Vec::new();
        match self {
            Self::Items(root) => {
                if let Some(rows) = member(root, array) {
                    for row in rows.as_array().ok_or_else(wrong_type)? {
                        if member(row, field).is_some_and(|v| Value::from(v) == *expected) {
                            let mut value = Value::from(row);
                            value.sort_all_objects();
                            selected.push(serde_json::to_string(&value)?);
                        }
                    }
                }
            }
            Self::Full(root) => {
                if let Some(rows) = root.get(array) {
                    for row in rows.as_array().ok_or_else(wrong_type)? {
                        if row.get(field) == Some(expected) {
                            selected.push(serde_json::to_string(&canonical(row))?);
                        }
                    }
                }
            }
        }
        Ok(selected)
    }
}

fn invalid(query: &str) -> Error {
    Error::Query {
        query: query.into(),
        reason: "expected path:<dotted-glob>, field:<name>:<JSON-value> or item:<array>:<field>:<JSON-value>".into(),
    }
}
fn add(hash: &mut Hash, path: &str, value: &Value) -> Result<(), Error> {
    hash.field(path);
    hash.field(&serde_json::to_string(&canonical(value))?);
    Ok(())
}
fn canonical(value: &Value) -> Value {
    let mut value = value.clone();
    value.sort_all_objects();
    value
}

fn bare_segment(s: &str) -> bool {
    !s.is_empty()
        && s.bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"_-".contains(&b))
}

fn exact_path<'a>(root: &'a Value, pattern: &str) -> Option<&'a Value> {
    pattern.split('.').try_fold(root, |node, key| match node {
        Value::Array(items) if key == "0" || !key.starts_with('0') => {
            items.get(key.parse::<usize>().ok()?)
        }
        Value::Object(map) => map.get(key),
        _ => None,
    })
}

fn inventory(root: &Value) -> BTreeMap<String, &Value> {
    let mut values = BTreeMap::new();
    collect(root, "", &mut values);
    values
}
fn collect<'a>(value: &'a Value, path: &str, values: &mut BTreeMap<String, &'a Value>) {
    values.insert(path.into(), value);
    match value {
        Value::Object(object) => {
            for (key, value) in object {
                let segment = if bare_segment(key) {
                    key.clone()
                } else {
                    serde_json::to_string(key).expect("JSON strings serialize")
                };
                collect(value, &join(path, &segment), values);
            }
        }
        Value::Array(array) => {
            for (i, value) in array.iter().enumerate() {
                collect(value, &join(path, &i.to_string()), values);
            }
        }
        _ => {}
    }
}
fn join(path: &str, segment: &str) -> String {
    if path.is_empty() {
        segment.into()
    } else {
        format!("{path}.{segment}")
    }
}
