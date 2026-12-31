package com.dazzlingwuming.easyktv

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Intent
import android.content.pm.ServiceInfo
import android.net.ConnectivityManager
import android.net.LinkProperties
import android.net.Network
import android.net.NetworkCapabilities
import android.os.Build
import android.os.IBinder
import android.os.PowerManager
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import java.net.Inet4Address
import java.util.concurrent.Executors

class KtvRuntimeService : Service() {
    private val runtimeExecutor = Executors.newSingleThreadExecutor()
    private var wakeLock: PowerManager.WakeLock? = null
    private lateinit var connectivityManager: ConnectivityManager
    private var networkCallback: ConnectivityManager.NetworkCallback? = null
    @Volatile
    private var currentLanIpv4: String = ""

    override fun onCreate() {
        super.onCreate()
        createNotificationChannel()
        startRuntimeForeground(buildNotification(getString(R.string.runtime_notification)))
        acquireWakeLock()
        connectivityManager = (
            getSystemService(CONNECTIVITY_SERVICE) as ConnectivityManager
        )
        currentLanIpv4 = resolveLanIpv4()
        registerNetworkObserver()
        runtimeStatus = "preparing"
        runtimeExecutor.execute(::startEmbeddedRuntime)
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int =
        START_STICKY

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onDestroy() {
        networkCallback?.let { callback ->
            runCatching { connectivityManager.unregisterNetworkCallback(callback) }
        }
        networkCallback = null
        stopEmbeddedRuntime()
        wakeLock?.let {
            if (it.isHeld) {
                it.release()
            }
        }
        runtimeExecutor.shutdownNow()
        super.onDestroy()
    }

    private fun startEmbeddedRuntime() {
        try {
            val paths = RuntimeAssetInstaller.install(this)
            runtimeStatus = "starting"
            if (!Python.isStarted()) {
                Python.start(AndroidPlatform(this))
            }
            val module = Python.getInstance().getModule("ktv_lab.android_entry")
            module.callAttr(
                "start_server",
                paths.projectRoot.absolutePath,
                paths.webRoot.absolutePath,
                paths.mediaRoot.absolutePath,
                paths.catalogPath.absolutePath,
                paths.privateRoot.absolutePath,
                paths.separatorAssets.absolutePath,
                applicationInfo.nativeLibraryDir,
                paths.storageStateFile.absolutePath,
                LOCAL_PORT,
                currentLanIpv4,
            )
            runtimeStatus = "running"
        } catch (error: Throwable) {
            runtimeStatus = "error:${error.javaClass.simpleName}: ${error.message.orEmpty()}"
            val manager = (
                getSystemService(NOTIFICATION_SERVICE) as NotificationManager
            )
            manager.notify(
                NOTIFICATION_ID,
                buildNotification(getString(R.string.runtime_error)),
            )
        }
    }

    private fun stopEmbeddedRuntime() {
        if (Python.isStarted()) {
            runCatching {
                Python.getInstance()
                    .getModule("ktv_lab.android_entry")
                    .callAttr("stop_server")
            }
        }
        runtimeStatus = "stopped"
    }

    private fun registerNetworkObserver() {
        val callback = object : ConnectivityManager.NetworkCallback() {
            override fun onAvailable(network: Network) {
                refreshLanIpv4()
            }

            override fun onLinkPropertiesChanged(
                network: Network,
                linkProperties: LinkProperties,
            ) {
                refreshLanIpv4()
            }

            override fun onLost(network: Network) {
                refreshLanIpv4()
            }
        }
        networkCallback = callback
        connectivityManager.registerDefaultNetworkCallback(callback)
    }

    private fun refreshLanIpv4() {
        val updated = resolveLanIpv4()
        if (updated == currentLanIpv4) return
        currentLanIpv4 = updated
        if (!Python.isStarted() || runtimeExecutor.isShutdown) return
        runCatching {
            runtimeExecutor.execute {
                runCatching {
                    Python.getInstance()
                        .getModule("ktv_lab.android_entry")
                        .callAttr("set_join_host", updated)
                }
            }
        }
    }

    private fun resolveLanIpv4(): String {
        val activeNetwork = connectivityManager.activeNetwork
        val orderedNetworks = ArrayList<Network>()
        if (activeNetwork != null) orderedNetworks.add(activeNetwork)
        for (network in connectivityManager.allNetworks) {
            if (!orderedNetworks.contains(network)) orderedNetworks.add(network)
        }

        var selectedAddress = ""
        var selectedNetworkPriority = Int.MAX_VALUE
        var selectedAddressPriority = Int.MAX_VALUE
        for (network in orderedNetworks) {
            val capabilities = connectivityManager.getNetworkCapabilities(network)
                ?: continue
            val isWifi = capabilities.hasTransport(NetworkCapabilities.TRANSPORT_WIFI)
            val isEthernet = capabilities.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET)
            if (!isWifi && !isEthernet) continue
            val networkPriority = when {
                network == activeNetwork -> 0
                isWifi -> 1
                else -> 2
            }
            val properties = connectivityManager.getLinkProperties(network) ?: continue
            for (linkAddress in properties.linkAddresses) {
                val address = linkAddress.address
                if (address !is Inet4Address) continue
                if (
                    address.isAnyLocalAddress ||
                    address.isLoopbackAddress ||
                    address.isLinkLocalAddress
                ) {
                    continue
                }
                val value = address.hostAddress ?: continue
                val addressPriority = if (address.isSiteLocalAddress) 0 else 1
                val isBetter =
                    networkPriority < selectedNetworkPriority ||
                    (
                        networkPriority == selectedNetworkPriority &&
                        addressPriority < selectedAddressPriority
                    ) ||
                    (
                        networkPriority == selectedNetworkPriority &&
                        addressPriority == selectedAddressPriority &&
                        (selectedAddress.isEmpty() || value < selectedAddress)
                    )
                if (isBetter) {
                    selectedAddress = value
                    selectedNetworkPriority = networkPriority
                    selectedAddressPriority = addressPriority
                }
            }
        }
        return selectedAddress
    }

    private fun acquireWakeLock() {
        val manager = getSystemService(POWER_SERVICE) as PowerManager
        wakeLock = manager.newWakeLock(
            PowerManager.PARTIAL_WAKE_LOCK,
            "$packageName:localKtvRuntime",
        ).apply {
            setReferenceCounted(false)
            acquire()
        }
    }

    private fun startRuntimeForeground(notification: Notification) {
        if (Build.VERSION.SDK_INT >= 34) {
            startForeground(
                NOTIFICATION_ID,
                notification,
                ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE,
            )
        } else {
            startForeground(NOTIFICATION_ID, notification)
        }
    }

    private fun createNotificationChannel() {
        if (Build.VERSION.SDK_INT < 26) {
            return
        }
        val manager = getSystemService(NOTIFICATION_SERVICE) as NotificationManager
        manager.createNotificationChannel(
            NotificationChannel(
                CHANNEL_ID,
                getString(R.string.runtime_channel),
                NotificationManager.IMPORTANCE_LOW,
            ).apply {
                description = getString(R.string.runtime_notification)
                setShowBadge(false)
            },
        )
    }

    private fun buildNotification(content: String): Notification {
        val launchIntent = Intent(this, MainActivity::class.java)
        val pendingIntent = PendingIntent.getActivity(
            this,
            0,
            launchIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
        val builder = if (Build.VERSION.SDK_INT >= 26) {
            Notification.Builder(this, CHANNEL_ID)
        } else {
            Notification.Builder(this)
        }
        return builder
            .setSmallIcon(R.drawable.ic_launcher)
            .setContentTitle(getString(R.string.app_name))
            .setContentText(content)
            .setContentIntent(pendingIntent)
            .setOngoing(true)
            .setCategory(Notification.CATEGORY_SERVICE)
            .build()
    }

    companion object {
        const val LOCAL_PORT = 8765
        const val LOCAL_URL = "http://127.0.0.1:$LOCAL_PORT/"
        private const val CHANNEL_ID = "easy_ktv_runtime"
        private const val NOTIFICATION_ID = 8765

        @Volatile
        var runtimeStatus: String = "stopped"
            private set
    }
}
