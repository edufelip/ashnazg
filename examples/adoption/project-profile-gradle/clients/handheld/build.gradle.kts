plugins {
    id("com.android.application")
}

/* A nested /* comment */ hides applicationId = "org.example.comment" here. */
android {
    namespace = "com.example.parcels.ui"
    compileSdk = 35
    defaultConfig {
        applicationId = "com.example.parcels"
        minSdk = 24
    }
    flavorDimensions += listOf("region", "stage")
    productFlavors {
        create("trial") {
            dimension = "stage"
            applicationIdSuffix = ".trial"
        }
        create("live") { dimension = "stage" }
        create("north") { dimension = "region" }
        create("south") {
            dimension = "region"
            applicationId = "org.example.southparcels"
        }
    }
    buildTypes {
        debug { applicationIdSuffix = ".debug" }
        release { isMinifyEnabled = true }
    }
}
