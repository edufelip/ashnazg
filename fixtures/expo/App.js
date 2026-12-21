import React, {useState} from 'react';
import {Pressable, StatusBar, StyleSheet, Text, TextInput, View} from 'react-native';

export default function App() {
  const [count, setCount] = useState(0);
  const [text, setText] = useState('');

  return (
    <View style={styles.container}>
      <StatusBar barStyle="dark-content" />
      <Text testID="bundle-sentinel">ashnazg.expo.v1</Text>
      <Pressable
        testID="engine-button"
        accessibilityRole="button"
        accessibilityLabel={`Expo count: ${count}`}
        accessible
        style={styles.button}
        onPress={() => setCount(previous => previous + 1)}>
        <Text style={styles.buttonText}>{`Expo count: ${count}`}</Text>
      </Pressable>
      <TextInput
        testID="rn-input"
        value={text}
        onChangeText={setText}
        placeholder="Unicode"
        style={styles.input}
      />
    </View>
  );
}

const styles = StyleSheet.create({
  container: {
    flex: 1,
    padding: 20,
    paddingTop: (StatusBar.currentHeight || 0) + 32,
  },
  button: {
    backgroundColor: '#174470',
    padding: 22,
    marginVertical: 20,
  },
  buttonText: {
    color: 'white',
    fontSize: 20,
  },
  input: {
    borderWidth: 1,
    padding: 16,
  },
});
