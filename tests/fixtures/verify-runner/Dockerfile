# The verifier image of the Docker tests of the verify runner (plan 153, p6). Python and Git come from the Python
# image; Node.js and npm are copied from the Node.js image (`tld ops spec` requires both). Both bases are pinned by
# digest, so the tests run the same image everywhere. Nothing is installed with a package manager.
FROM node:22-slim@sha256:c88745c2d38bc82ba20d2bdfdb18423b1d2b8968dbcfc6dbae140044ed14b31e AS node

FROM python:3.13@sha256:c755b9da2bbf247d2ee0b9ea65436657f28b6e16fe086a8f5a3db99eea1d46de
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules/npm /usr/local/lib/node_modules/npm
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm
