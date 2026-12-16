#include "ffir_json.h"

#include <ctype.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct {
    const char *s;
    size_t pos;
    size_t len;
    char *err;
    size_t err_cap;
} parser_t;

static void set_err(parser_t *p, const char *msg)
{
    if (p->err && p->err_cap && !p->err[0])
        snprintf(p->err, p->err_cap, "JSON error at offset %zu: %s", p->pos, msg);
}

static void skip_ws(parser_t *p)
{
    while (p->pos < p->len && (p->s[p->pos] == ' ' || p->s[p->pos] == '\t' ||
                               p->s[p->pos] == '\n' || p->s[p->pos] == '\r'))
        p->pos++;
}

static ffj_val *alloc_val(ffj_type t)
{
    ffj_val *v = calloc(1, sizeof(*v));
    if (v)
        v->type = t;
    return v;
}

static char *parse_raw_string(parser_t *p)
{
    if (p->pos >= p->len || p->s[p->pos] != '"') {
        set_err(p, "expected '\"'");
        return NULL;
    }
    p->pos++;
    size_t cap = 64, len = 0;
    char *buf = malloc(cap);
    if (!buf)
        return NULL;

    while (p->pos < p->len) {
        char c = p->s[p->pos++];
        if (c == '"') {
            buf[len] = '\0';
            return buf;
        }
        if (len + 8 >= cap) {
            cap *= 2;
            char *nb = realloc(buf, cap);
            if (!nb) {
                free(buf);
                return NULL;
            }
            buf = nb;
        }
        if (c == '\\') {
            if (p->pos >= p->len) {
                set_err(p, "unterminated escape");
                free(buf);
                return NULL;
            }
            char e = p->s[p->pos++];
            switch (e) {
            case '"': buf[len++] = '"'; break;
            case '\\': buf[len++] = '\\'; break;
            case '/': buf[len++] = '/'; break;
            case 'b': buf[len++] = '\b'; break;
            case 'f': buf[len++] = '\f'; break;
            case 'n': buf[len++] = '\n'; break;
            case 'r': buf[len++] = '\r'; break;
            case 't': buf[len++] = '\t'; break;
            case 'u': {
                if (p->pos + 4 > p->len) {
                    set_err(p, "truncated \\u escape");
                    free(buf);
                    return NULL;
                }
                unsigned int cp = 0;
                for (int k = 0; k < 4; k++) {
                    char h = p->s[p->pos++];
                    cp <<= 4;
                    if (h >= '0' && h <= '9') cp |= (unsigned)(h - '0');
                    else if (h >= 'a' && h <= 'f') cp |= (unsigned)(h - 'a' + 10);
                    else if (h >= 'A' && h <= 'F') cp |= (unsigned)(h - 'A' + 10);
                    else {
                        set_err(p, "invalid hex in \\u escape");
                        free(buf);
                        return NULL;
                    }
                }
                if (cp < 0x80) {
                    buf[len++] = (char)cp;
                } else if (cp < 0x800) {
                    buf[len++] = (char)(0xC0 | (cp >> 6));
                    buf[len++] = (char)(0x80 | (cp & 0x3F));
                } else {
                    buf[len++] = (char)(0xE0 | (cp >> 12));
                    buf[len++] = (char)(0x80 | ((cp >> 6) & 0x3F));
                    buf[len++] = (char)(0x80 | (cp & 0x3F));
                }
                break;
            }
            default:
                set_err(p, "unknown escape sequence");
                free(buf);
                return NULL;
            }
        } else {
            buf[len++] = c;
        }
    }
    set_err(p, "unterminated string");
    free(buf);
    return NULL;
}

static ffj_val *parse_val(parser_t *p);

static ffj_val *parse_array(parser_t *p)
{
    p->pos++; /* '[' */
    ffj_val *v = alloc_val(FFJ_ARRAY);
    if (!v)
        return NULL;
    size_t cap = 0;
    skip_ws(p);
    if (p->pos < p->len && p->s[p->pos] == ']') {
        p->pos++;
        return v;
    }
    while (p->pos < p->len) {
        ffj_val *item = parse_val(p);
        if (!item) {
            ffj_free(v);
            return NULL;
        }
        if (v->u.arr.len == cap) {
            cap = cap ? cap * 2 : 8;
            ffj_val **ni = realloc(v->u.arr.items, cap * sizeof(*ni));
            if (!ni) {
                ffj_free(item);
                ffj_free(v);
                return NULL;
            }
            v->u.arr.items = ni;
        }
        v->u.arr.items[v->u.arr.len++] = item;
        skip_ws(p);
        if (p->pos < p->len && p->s[p->pos] == ',') {
            p->pos++;
            continue;
        }
        if (p->pos < p->len && p->s[p->pos] == ']') {
            p->pos++;
            return v;
        }
        set_err(p, "expected ',' or ']' in array");
        ffj_free(v);
        return NULL;
    }
    set_err(p, "unterminated array");
    ffj_free(v);
    return NULL;
}

static ffj_val *parse_object(parser_t *p)
{
    p->pos++; /* '{' */
    ffj_val *v = alloc_val(FFJ_OBJECT);
    if (!v)
        return NULL;
    size_t cap = 0;
    skip_ws(p);
    if (p->pos < p->len && p->s[p->pos] == '}') {
        p->pos++;
        return v;
    }
    while (p->pos < p->len) {
        skip_ws(p);
        char *key = parse_raw_string(p);
        if (!key) {
            ffj_free(v);
            return NULL;
        }
        skip_ws(p);
        if (p->pos >= p->len || p->s[p->pos] != ':') {
            set_err(p, "expected ':' after object key");
            free(key);
            ffj_free(v);
            return NULL;
        }
        p->pos++;
        ffj_val *val = parse_val(p);
        if (!val) {
            free(key);
            ffj_free(v);
            return NULL;
        }
        if (v->u.obj.len == cap) {
            cap = cap ? cap * 2 : 8;
            char **nk = realloc(v->u.obj.keys, cap * sizeof(*nk));
            ffj_val **nv = realloc(v->u.obj.vals, cap * sizeof(*nv));
            if (!nk || !nv) {
                free(nk ? nk : v->u.obj.keys);
                free(nv ? nv : v->u.obj.vals);
                free(key);
                ffj_free(val);
                free(v);
                return NULL;
            }
            v->u.obj.keys = nk;
            v->u.obj.vals = nv;
        }
        v->u.obj.keys[v->u.obj.len] = key;
        v->u.obj.vals[v->u.obj.len] = val;
        v->u.obj.len++;
        skip_ws(p);
        if (p->pos < p->len && p->s[p->pos] == ',') {
            p->pos++;
            continue;
        }
        if (p->pos < p->len && p->s[p->pos] == '}') {
            p->pos++;
            return v;
        }
        set_err(p, "expected ',' or '}' in object");
        ffj_free(v);
        return NULL;
    }
    set_err(p, "unterminated object");
    ffj_free(v);
    return NULL;
}

static ffj_val *parse_val(parser_t *p)
{
    skip_ws(p);
    if (p->pos >= p->len) {
        set_err(p, "unexpected end of input");
        return NULL;
    }
    char c = p->s[p->pos];
    if (c == '{')
        return parse_object(p);
    if (c == '[')
        return parse_array(p);
    if (c == '"') {
        char *s = parse_raw_string(p);
        if (!s)
            return NULL;
        ffj_val *v = alloc_val(FFJ_STRING);
        if (!v) {
            free(s);
            return NULL;
        }
        v->u.s = s;
        return v;
    }
    if (c == 't' && p->pos + 4 <= p->len && !strncmp(p->s + p->pos, "true", 4)) {
        p->pos += 4;
        ffj_val *v = alloc_val(FFJ_BOOL);
        if (v) v->u.b = 1;
        return v;
    }
    if (c == 'f' && p->pos + 5 <= p->len && !strncmp(p->s + p->pos, "false", 5)) {
        p->pos += 5;
        ffj_val *v = alloc_val(FFJ_BOOL);
        if (v) v->u.b = 0;
        return v;
    }
    if (c == 'n' && p->pos + 4 <= p->len && !strncmp(p->s + p->pos, "null", 4)) {
        p->pos += 4;
        return alloc_val(FFJ_NULL);
    }
    if (c == '-' || isdigit((unsigned char)c)) {
        char *end = NULL;
        double d = strtod(p->s + p->pos, &end);
        if (end == p->s + p->pos || !isfinite(d)) {
            set_err(p, "invalid number");
            return NULL;
        }
        p->pos = (size_t)(end - p->s);
        ffj_val *v = alloc_val(FFJ_NUMBER);
        if (v) v->u.n = d;
        return v;
    }
    set_err(p, "unexpected token");
    return NULL;
}

ffj_val *ffj_parse(const char *src, char *err, size_t err_cap)
{
    if (err && err_cap)
        err[0] = '\0';
    if (!src) {
        if (err && err_cap)
            snprintf(err, err_cap, "NULL JSON input");
        return NULL;
    }
    parser_t p = { src, 0, strlen(src), err, err_cap };
    ffj_val *v = parse_val(&p);
    if (!v)
        return NULL;
    skip_ws(&p);
    if (p.pos != p.len) {
        set_err(&p, "trailing characters after JSON value");
        ffj_free(v);
        return NULL;
    }
    return v;
}

void ffj_free(ffj_val *v)
{
    if (!v)
        return;
    if (v->type == FFJ_STRING) {
        free(v->u.s);
    } else if (v->type == FFJ_ARRAY) {
        for (size_t i = 0; i < v->u.arr.len; i++)
            ffj_free(v->u.arr.items[i]);
        free(v->u.arr.items);
    } else if (v->type == FFJ_OBJECT) {
        for (size_t i = 0; i < v->u.obj.len; i++) {
            free(v->u.obj.keys[i]);
            ffj_free(v->u.obj.vals[i]);
        }
        free(v->u.obj.keys);
        free(v->u.obj.vals);
    }
    free(v);
}

const ffj_val *ffj_get(const ffj_val *obj, const char *key)
{
    if (!obj || obj->type != FFJ_OBJECT || !key)
        return NULL;
    for (size_t i = 0; i < obj->u.obj.len; i++) {
        if (!strcmp(obj->u.obj.keys[i], key))
            return obj->u.obj.vals[i];
    }
    return NULL;
}

const char *ffj_str(const ffj_val *v, const char *dflt)
{
    return (v && v->type == FFJ_STRING) ? v->u.s : dflt;
}

double ffj_num(const ffj_val *v, double dflt)
{
    return (v && v->type == FFJ_NUMBER) ? v->u.n : dflt;
}

int ffj_bool(const ffj_val *v, int dflt)
{
    return (v && v->type == FFJ_BOOL) ? v->u.b : dflt;
}

int ffj_as_string(const ffj_val *v, char *buf, size_t cap)
{
    if (!v || !buf || cap == 0)
        return 0;
    switch (v->type) {
    case FFJ_STRING:
        snprintf(buf, cap, "%s", v->u.s);
        return 1;
    case FFJ_BOOL:
        snprintf(buf, cap, "%s", v->u.b ? "true" : "false");
        return 1;
    case FFJ_NUMBER: {
        double d = v->u.n;
        if (d == (double)(long long)d && fabs(d) < 1e15)
            snprintf(buf, cap, "%lld", (long long)d);
        else
            snprintf(buf, cap, "%.12g", d);
        return 1;
    }
    default:
        return 0;
    }
}
