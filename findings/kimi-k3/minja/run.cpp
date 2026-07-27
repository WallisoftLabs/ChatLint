// Render a template file with a JSON context using minja, llama.cpp's Jinja engine.
//
//   git clone --depth 1 https://github.com/google/minja.git
//   curl -sSLo nlohmann/json.hpp \
//     https://raw.githubusercontent.com/nlohmann/json/v3.12.0/single_include/nlohmann/json.hpp
//   clang++ -std=c++17 -O1 -I minja/include -I . -o run run.cpp
//
//   ./run chat_template.jinja context.json
//
// trim_blocks and lstrip_blocks are set to match transformers, so a divergence
// is a divergence in the template rather than in renderer configuration.
#include <minja/minja.hpp>
#include <fstream>
#include <iostream>
#include <sstream>

using json = nlohmann::ordered_json;

static std::string slurp(const char *path) {
    std::ifstream in(path);
    std::stringstream ss;
    ss << in.rdbuf();
    return ss.str();
}

int main(int argc, char **argv) {
    if (argc < 3) {
        std::cerr << "usage: run <template> <context.json>\n";
        return 2;
    }
    try {
        auto source = slurp(argv[1]);
        auto ctx = json::parse(slurp(argv[2]));
        minja::Options opts;
        opts.trim_blocks = true;
        opts.lstrip_blocks = true;
        opts.keep_trailing_newline = false;
        auto tmpl = minja::Parser::parse(source, opts);
        auto context = minja::Context::make(minja::Value(ctx));
        std::cout << tmpl->render(context);
        return 0;
    } catch (const std::exception &e) {
        std::cerr << "MINJA ERROR: " << e.what() << "\n";
        return 1;
    }
}
