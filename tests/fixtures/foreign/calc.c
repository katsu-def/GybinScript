/* Fixture for Test_Foreign.gbn: plain C functions called from GybinScript. */
#include <math.h>
#include <string.h>
#include <stdbool.h>

#define C_VERSION 3
#define C_PI_ISH 3.14159
#define C_GREETING "hello from C"

int c_add(int a, int b) { return a + b; }
double c_hypot(double x, double y) { return sqrt(x * x + y * y); }
unsigned long long c_big(unsigned int n) { return (unsigned long long)n * 1000000007ULL; }
bool c_is_even(int n) { return n % 2 == 0; }
int c_strlen(const char *s) { return (int)strlen(s); }
const char *c_greeting(void) { return "string from C"; }
long c_sum(const int *values, int n) { long t = 0; for (int i = 0; i < n; i++) t += values[i]; return t; }
void c_scale(double *values, int n, double factor) { for (int i = 0; i < n; i++) values[i] *= factor; }
void c_squares(int a[], int n) { for (int i = 0; i < n; i++) a[i] = i * i; }
static int counter = 0;
int c_tick(void) { return ++counter; }
static int hidden(int x) { return x * 2; }
int c_uses_hidden(int x) { return hidden(x) + 1; }
// int c_fake(int a) { return a; }   <- inside a comment: not a function
