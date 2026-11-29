package com.aibrain

import android.app.Application
import com.aibrain.di.AppContainer

class AIBrainApplication : Application() {
    lateinit var container: AppContainer
        private set

    override fun onCreate() {
        super.onCreate()
        container = AppContainer(this)
    }
}
