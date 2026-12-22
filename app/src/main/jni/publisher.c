// Read counters for a borrowed duplicate of this app's publisher socket only.
#include <jni.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <stddef.h>
#include <sys/socket.h>

JNIEXPORT jboolean JNICALL Java_org_lightninggoats_shield_LabConnection_tcpInfo(
        JNIEnv *env, jobject self __attribute__((unused)), jint fd, jlongArray values) {
    if (fd < 0 || !values || (*env)->GetArrayLength(env, values) != 7) return JNI_FALSE;
    struct tcp_info info = {0};
    socklen_t length = sizeof(info);
    if (getsockopt(fd, IPPROTO_TCP, TCP_INFO, &info, &length) != 0 ||
        length < offsetof(struct tcp_info, tcpi_total_retrans) + sizeof(info.tcpi_total_retrans))
        return JNI_FALSE;
    const jlong data[] = {
        info.tcpi_total_retrans, info.tcpi_rtt, info.tcpi_rto, info.tcpi_snd_cwnd,
        info.tcpi_unacked, info.tcpi_backoff,
        length >= offsetof(struct tcp_info, tcpi_data_segs_out) + sizeof(info.tcpi_data_segs_out)
            ? (jlong)info.tcpi_data_segs_out : -1LL
    };
    (*env)->SetLongArrayRegion(env, values, 0, 7, data);
    return JNI_TRUE;
}
