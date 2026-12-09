# ES + IK 中文分词镜像（由 docker-compose 的 es 服务构建）
#
# 为什么不再"启动时装插件"：
#   1) 原方案要把宿主机上的 zip bind-mount 进容器。macOS 的 /home 是只读 autofs
#      (touch /home/x 报 ENOTSUP)，路径写死必然挂不上；而且源文件不存在时，
#      Docker 会在宿主机的同名路径上建一个**空目录**，容器里 file:// 安装直接失败。
#   2) 插件安装放在 command 里，每次 recreate 都要重装，把失败点永久留在启动路径上。
#
# 改为构建期安装后：插件与 ES 版本在同一处钉死，运行期不依赖宿主机文件，也不依赖网络。
#
# 构建前置：先跑 scripts/fetch_ik.sh，把 zip 落到 docker/ik.zip（已 gitignore）。
# 若构建期网络可直连 get.infini.cloud，可改用文件末尾注释里的联网版本。

ARG ES_IMAGE=swr.cn-north-4.myhuaweicloud.com/ddn-k8s/docker.io/elasticsearch:8.19.23-linuxarm64
FROM ${ES_IMAGE}

# IK 的 plugin-descriptor.properties 里写着 elasticsearch.version=<版本>，
# 必须与服务端完全一致，否则插件加载期报 "was built for Elasticsearch version X
# but version Y is running"，容器直接起不来。所以 ES 与 IK 只能成对升级。
ARG IK_VERSION=8.19.23
ARG IK_SHA256=53450ae33d9d19d544354c616fa43f32667af25874a95c76e145172b8e32f254

# `--chown` 不是可选项：ES 官方镜像默认以 uid 1000(elasticsearch) 运行，而 COPY
# 落盘的文件属主是 root；/tmp 又带粘滞位（drwxrwxrwt），只有文件属主或目录属主
# 能删。不 chown 的话插件**已经装成功**了，却会在最后一句 `rm -f` 上以
# "Operation not permitted" 让整个构建失败——报错信息指向清理动作，与真正的
# 失败原因（权限）无关，很容易被误读成插件没装上。
COPY --chown=1000:0 docker/ik.zip /tmp/ik.zip

RUN echo "${IK_SHA256}  /tmp/ik.zip" | sha256sum -c - \
 && /usr/share/elasticsearch/bin/elasticsearch-plugin install --batch file:///tmp/ik.zip \
 && rm -f /tmp/ik.zip

# 装完确认真落盘了，别等运行期建索引时才发现插件没进镜像
RUN ls -1 /usr/share/elasticsearch/plugins/analysis-ik/ | head -3

# --- 联网构建版本：把上面 COPY + RUN 换成下面这段 ---
# RUN curl -fsSL --retry 5 --retry-delay 2 -o /tmp/ik.zip \
#       "https://get.infini.cloud/elasticsearch/analysis-ik/${IK_VERSION}" \
#  && echo "${IK_SHA256}  /tmp/ik.zip" | sha256sum -c - \
#  && /usr/share/elasticsearch/bin/elasticsearch-plugin install --batch file:///tmp/ik.zip \
#  && rm -f /tmp/ik.zip
