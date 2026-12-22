// Observations only. Never acquire a buffer or wait for a fence on the program thread.
#include <jni.h>
#include <EGL/egl.h>
#include <EGL/eglext.h>
#include <string.h>

#define JNI(name) Java_org_lightninggoats_shield_Presentation_##name
#define UNUSED __attribute__((unused))

static _Thread_local PFNEGLGETNEXTFRAMEIDANDROIDPROC next_id;
static _Thread_local PFNEGLGETFRAMETIMESTAMPSANDROIDPROC timestamps;

JNIEXPORT jint JNICALL JNI(enable)(JNIEnv *env UNUSED, jobject self UNUSED) {
    EGLDisplay dpy = eglGetCurrentDisplay();
    EGLSurface win = eglGetCurrentSurface(EGL_DRAW);
    const char *extensions = eglQueryString(dpy, EGL_EXTENSIONS);
    if (!extensions || !strstr(extensions, "EGL_ANDROID_get_frame_timestamps")) return 0;
    next_id = (PFNEGLGETNEXTFRAMEIDANDROIDPROC) eglGetProcAddress("eglGetNextFrameIdANDROID");
    timestamps = (PFNEGLGETFRAMETIMESTAMPSANDROIDPROC) eglGetProcAddress("eglGetFrameTimestampsANDROID");
    PFNEGLGETFRAMETIMESTAMPSUPPORTEDANDROIDPROC supported =
        (PFNEGLGETFRAMETIMESTAMPSUPPORTEDANDROIDPROC) eglGetProcAddress("eglGetFrameTimestampSupportedANDROID");
    if (!next_id || !timestamps || !supported ||
        !eglSurfaceAttrib(dpy, win, EGL_TIMESTAMPS_ANDROID, EGL_TRUE)) return 0;
    int mask = 0;
    if (supported(dpy, win, EGL_DISPLAY_PRESENT_TIME_ANDROID)) mask |= 1;
    if (supported(dpy, win, EGL_COMPOSITION_LATCH_TIME_ANDROID)) mask |= 2;
    return mask;
}

JNIEXPORT jlong JNICALL JNI(next)(JNIEnv *env UNUSED, jobject self UNUSED) {
    EGLuint64KHR id = 0;
    if (!next_id || !next_id(eglGetCurrentDisplay(), eglGetCurrentSurface(EGL_DRAW), &id)) return -1;
    return (jlong)id;
}

JNIEXPORT jboolean JNICALL JNI(read)(JNIEnv *env, jobject self UNUSED,
                                      jlong id, jint mask, jlongArray output) {
    if (!timestamps || mask < 1 || mask > 3 || !output || (*env)->GetArrayLength(env, output) < 2)
        return JNI_FALSE;
    const EGLint fields[2] = {EGL_DISPLAY_PRESENT_TIME_ANDROID, EGL_COMPOSITION_LATCH_TIME_ANDROID};
    EGLnsecsANDROID values[2] = {EGL_TIMESTAMP_INVALID_ANDROID, EGL_TIMESTAMP_INVALID_ANDROID};
    int start = (mask & 1) ? 0 : 1;
    if (!timestamps(eglGetCurrentDisplay(), eglGetCurrentSurface(EGL_DRAW), (EGLuint64KHR)id,
                    mask == 3 ? 2 : 1, fields + start, values + start)) return JNI_FALSE;
    jlong result[2] = {(jlong)values[0], (jlong)values[1]};
    (*env)->SetLongArrayRegion(env, output, 0, 2, result);
    return JNI_TRUE;
}
