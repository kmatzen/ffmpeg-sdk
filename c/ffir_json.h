#ifndef FFIR_JSON_H
#define FFIR_JSON_H

#include <stddef.h>

typedef enum {
    FFJ_NULL = 0,
    FFJ_BOOL,
    FFJ_NUMBER,
    FFJ_STRING,
    FFJ_ARRAY,
    FFJ_OBJECT
} ffj_type;

typedef struct ffj_val ffj_val;

struct ffj_val {
    ffj_type type;
    union {
        int b;
        double n;
        char *s;
        struct {
            ffj_val **items;
            size_t len;
        } arr;
        struct {
            char **keys;
            ffj_val **vals;
            size_t len;
        } obj;
    } u;
};

ffj_val *ffj_parse(const char *src, char *err, size_t err_cap);
void ffj_free(ffj_val *v);

const ffj_val *ffj_get(const ffj_val *obj, const char *key);
const char *ffj_str(const ffj_val *v, const char *dflt);
double ffj_num(const ffj_val *v, double dflt);
int ffj_bool(const ffj_val *v, int dflt);
int ffj_as_string(const ffj_val *v, char *buf, size_t cap);

#endif
