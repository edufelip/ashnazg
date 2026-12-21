import React, {useState} from 'react';
import {AppRegistry, Pressable, StatusBar, Text, TextInput, View} from 'react-native';

// This label can only be produced by the bundled JS running inside Hermes.
function EngineCounter() {
  const [count, setCount] = useState(0);
  const [text, setText] = useState('');
  const engine = global.HermesInternal ? 'Hermes' : 'Unexpected JS engine';
  const title = engine + ' count: ' + count;
  return (
    <View style={{flex: 1, padding: 20, paddingTop: (StatusBar.currentHeight ?? 0) + 32}}>
      <Text testID="bundle-sentinel">ashnazg.hermes.v1</Text>
      <Pressable
        testID="engine-button"
        accessibilityRole="button"
        accessibilityLabel={title}
        accessible
        style={{backgroundColor: '#174470', padding: 22, marginVertical: 20}}
        onPress={() => setCount(previous => previous + 1)}>
        <Text style={{color: 'white', fontSize: 20}}>{title}</Text>
      </Pressable>
      <TextInput testID="rn-input" value={text} onChangeText={setText}
        placeholder="Unicode" style={{borderWidth: 1, padding: 16}}/>
    </View>
  );
}

AppRegistry.registerComponent('AshnazgRNFixture', () => EngineCounter);
