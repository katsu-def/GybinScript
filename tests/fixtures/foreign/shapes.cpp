// Fixture for Test_Foreign.gbn: C++ functions (their names are mangled; the wrappers hide that).
#include <string>
namespace inner { int in_namespace(int x) { return x; } }
int cpp_area(int w, int h) { return w * h; }
double cpp_mean(const double *v, int n) { double s = 0; for (int i = 0; i < n; i++) s += v[i]; return n ? s / n : 0; }
int cpp_twice(int x) { return 2 * x; }
int cpp_twice(int x, int y) { return 2 * (x + y); }
template <typename T> T cpp_ident(T v) { return v; }
std::string cpp_label() { return "unsupported"; }
extern "C" int cpp_already_c(int x) { return x + 100; }
int cpp_with_default(int a, int b = 5) { return a + b; }
bool cpp_flag(bool on) { return !on; }
