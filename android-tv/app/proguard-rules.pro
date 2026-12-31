-keep class com.chaquo.python.** { *; }
-keep class com.dazzlingwuming.easyktv.media.AndroidMediaBridge { *; }
-keep interface com.dazzlingwuming.easyktv.media.EncodingProgressListener { *; }
-keepclassmembers class * {
    @android.webkit.JavascriptInterface <methods>;
}
-keepclasseswithmembernames class * {
    native <methods>;
}
