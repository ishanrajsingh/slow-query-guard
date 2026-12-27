// The demo on Azure Container Apps. It scales to zero, so it costs nothing while nobody visits.
param location string = resourceGroup().location
param image string
param sourceUrl string = ''

resource environment 'Microsoft.App/managedEnvironments@2024-03-01' = {
  name: 'slowguard'
  location: location
  properties: {} // no Log Analytics workspace, which would be billed separately
}

resource demo 'Microsoft.App/containerApps@2024-03-01' = {
  name: 'slowguard-demo'
  location: location
  properties: {
    managedEnvironmentId: environment.id
    configuration: {
      ingress: {
        external: true
        targetPort: 8080
        allowInsecure: false
      }
    }
    template: {
      containers: [
        {
          name: 'demo'
          image: image
          env: [{ name: 'SOURCE_URL', value: sourceUrl }]
          resources: {
            cpu: json('0.5')
            memory: '1Gi'
          }
        }
      ]
      scale: {
        minReplicas: 0
        maxReplicas: 1 // caps the cost, whatever the traffic
      }
    }
  }
}

output url string = 'https://${demo.properties.configuration.ingress.fqdn}'
